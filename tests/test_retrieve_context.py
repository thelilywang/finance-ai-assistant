"""自檢 retrieve_context 的 query embedding 快取與平行預取，不碰真實 Ollama / DB。"""
import datetime as dt
import threading
import time
from unittest.mock import MagicMock

import pytest

import src.graph as graph
from src import vectorstore


class _Embeddings:
    def __init__(self):
        self.calls = []

    def embed_query(self, question):
        self.calls.append(question)
        return [float(len(self.calls)), 2.0]


@pytest.fixture(autouse=True)
def _no_pool_stats(monkeypatch):
    # 不連 DB，pool 統計只是 log 欄位，給個空的即可
    monkeypatch.setattr(graph.pool, "get_stats", lambda: {})
    # 本機 .env 可能開了 rerank，這裡一律關掉
    monkeypatch.setattr(graph.config, "RERANK_URL", "")
    yield
    graph._clear_embedding_cache()


@pytest.fixture
def fake_embeddings(monkeypatch):
    fake = _Embeddings()
    monkeypatch.setattr(graph, "embeddings", fake)
    return fake


def test_embedding_cache_ttl_and_lru(monkeypatch, fake_embeddings):
    # --- TTL/LRU：相同 query 命中、向量不洩漏可變參照、模型切換與過期皆 miss ---
    monkeypatch.setattr(graph.config, "EMBEDDING_CACHE_MAX_ENTRIES", 2)
    monkeypatch.setattr(graph.config, "EMBEDDING_CACHE_TTL_SECONDS", 10)
    now = [100.0]
    monkeypatch.setattr(graph.time, "monotonic", lambda: now[0])
    graph._clear_embedding_cache()

    first, hit = graph._embed_query_cached("AAPL 營收")
    assert hit is False  # 第一次必然 miss
    first[0] = 999.0
    assert graph._embed_query_cached("AAPL 營收") == ([1.0, 2.0], True)
    assert fake_embeddings.calls == ["AAPL 營收"]

    original_model = graph.config.EMBEDDING_MODEL
    monkeypatch.setattr(graph.config, "EMBEDDING_MODEL", "another-model")
    assert graph._embed_query_cached("AAPL 營收")[1] is False
    assert len(fake_embeddings.calls) == 2  # model 是 cache key 的一部分
    monkeypatch.setattr(graph.config, "EMBEDDING_MODEL", original_model)

    now[0] += 11
    assert graph._embed_query_cached("AAPL 營收")[1] is False
    assert len(fake_embeddings.calls) == 3  # TTL 過期


def test_embedding_cache_lru_eviction(fake_embeddings, monkeypatch):
    monkeypatch.setattr(graph.config, "EMBEDDING_CACHE_MAX_ENTRIES", 2)
    monkeypatch.setattr(graph.config, "EMBEDDING_CACHE_TTL_SECONDS", 10)
    graph._clear_embedding_cache()
    graph._embed_query_cached("q1")
    graph._embed_query_cached("q2")
    graph._embed_query_cached("q3")
    graph._embed_query_cached("q1")
    assert fake_embeddings.calls[-4:] == ["q1", "q2", "q3", "q1"]  # LRU 淘汰 q1


# --- 共用治具資料 ---
REPORT = {"id": 1, "source": "report", "doc_type": "financial_report", "company": "AAPL"}
COMPANY_NEWS = {"id": 2, "source": "company-news", "doc_type": "news", "company": "AAPL"}
MARKET_1 = {"id": 3, "source": "market-1", "doc_type": "news", "company": None}
MARKET_2 = {"id": 4, "source": "market-2", "doc_type": "news", "company": "MSFT"}
LATEST = {"id": 6, "source": "latest-report", "doc_type": "financial_report", "company": "AAPL"}


def _stable_search(_vector, **kwargs):
    if kwargs.get("latest_source_only"):
        return [LATEST]
    if kwargs.get("doc_type") == "news":
        return [COMPANY_NEWS]
    return [REPORT]


def test_parallel_prefetch_starts_together_and_orders_results(monkeypatch, fake_embeddings):
    # --- 主檢索、同公司新聞、最新財報候選同時開始；輸出順序維持既有規則 ---
    started = []
    started_lock = threading.Lock()
    all_started = threading.Event()

    def fake_search(_vector, **kwargs):
        with started_lock:
            started.append((time.monotonic(), kwargs))
            if len(started) == 3:
                all_started.set()
        assert all_started.wait(0.5), "三段可獨立檢索沒有同時啟動"
        if kwargs.get("latest_source_only"):
            return [LATEST]
        if kwargs.get("doc_type") == "news":
            return [COMPANY_NEWS]
        return [REPORT]

    monkeypatch.setattr(graph, "similarity_search", fake_search)
    out = graph.retrieve_context("AAPL 財報", company="AAPL", doc_type="financial_report")
    assert len(started) == 3
    assert max(t for t, _ in started) - min(t for t, _ in started) < 0.2
    # 最新一期財報排在最前面，舊資料仍保留在後（比較去年同期還要用得到）
    assert [d["id"] for d in out] == [6, 1, 2]
    assert out[0]["latest_period"] is True


def test_company_query_never_pulls_other_company_news(monkeypatch, fake_embeddings):
    # 有 company 的題目不補市場新聞：那段補充沒有相關性門檻，實測會把別家的財測
    # 寫成本題公司的風險。fake 模擬 DB：沒帶 company 過濾才會撈到別家／全域新聞。
    calls = []
    lock = threading.Lock()

    def db_like_search(_vector, **kwargs):
        with lock:
            calls.append(kwargs)
        if kwargs.get("company") is None:
            return [MARKET_1, MARKET_2]
        if kwargs.get("latest_source_only"):
            return [LATEST]
        if kwargs.get("doc_type") == "news":
            return [COMPANY_NEWS]
        return [REPORT]

    monkeypatch.setattr(graph, "similarity_search", db_like_search)
    results = []
    for parallel in (True, False):
        monkeypatch.setattr(graph.config, "RETRIEVE_PARALLEL", parallel)
        graph._clear_embedding_cache()
        out = graph.retrieve_context("AAPL 財報", company="AAPL", doc_type="financial_report")
        assert {d["company"] for d in out} == {"AAPL"}, f"混入非本題公司新聞（parallel={parallel}）"
        results.append(out)
    assert results[0] == results[1]
    with lock:
        assert all(c.get("company") == "AAPL" for c in calls)


def test_relaxed_doc_type_fallback(monkeypatch, fake_embeddings):
    def fallback_search(_vector, **kwargs):
        if kwargs.get("latest_source_only"):
            return [LATEST]
        if kwargs.get("doc_type") == "news":
            return [COMPANY_NEWS]
        if kwargs.get("doc_type") == "financial_report":
            return []
        return [REPORT]

    # doc_type 主檢索為空時仍放寬，並維持 relaxed 標記及既有補充順序。
    monkeypatch.setattr(graph, "similarity_search", fallback_search)
    out = graph.retrieve_context("AAPL 財報（fallback）", company="AAPL", doc_type="financial_report")
    # 放寬過 doc_type 代表財報撈不到，此時不得再插最新財報席位（id 6 不該出現）
    assert out[0]["id"] == 1 and out[0]["relaxed"] == "doc_type"
    assert [d["id"] for d in out] == [1, 2]

    # 循序路徑也要維持 doc_type 放寬與 relaxed 標記
    monkeypatch.setattr(graph.config, "RETRIEVE_PARALLEL", False)
    out = graph.retrieve_context("AAPL 財報（循序 fallback）", company="AAPL",
                                 doc_type="financial_report")
    assert [d["id"] for d in out] == [1, 2]
    assert out[0]["relaxed"] == "doc_type"


def test_unused_company_news_prefetch_does_not_block(monkeypatch, fake_embeddings):
    # 主結果已有新聞時，同公司新聞預取不會被採用、更不能在 executor 收尾時拖住回覆。
    company_started = threading.Event()
    release_company = threading.Event()
    existing_news = {"id": 5, "source": "existing-news", "doc_type": "news", "company": "AAPL"}

    def unused_candidate_search(_vector, **kwargs):
        if kwargs.get("latest_source_only"):
            return []
        if kwargs.get("doc_type") == "news":
            company_started.set()
            assert release_company.wait(1.0)
            return [COMPANY_NEWS]
        assert company_started.wait(0.5)
        return [existing_news]

    monkeypatch.setattr(graph, "similarity_search", unused_candidate_search)
    start = time.monotonic()
    out = graph.retrieve_context("AAPL 已有新聞", company="AAPL", doc_type="financial_report")
    elapsed = time.monotonic() - start
    release_company.set()
    assert elapsed < 0.2, "未採用的同公司新聞預取不應拖住結果"
    assert out == [existing_news]


def test_parallel_and_sequential_produce_same_result(monkeypatch, fake_embeddings):
    # --- 並行與循序必須產生相同結果：這是 RETRIEVE_PARALLEL 能當回退開關的前提 ---
    monkeypatch.setattr(graph, "similarity_search", _stable_search)
    for case in (
        {"company": "AAPL", "doc_type": "financial_report"},
        {"company": "AAPL", "doc_type": None},
        {"company": "AAPL", "doc_type": "financial_report", "news_since_days": 7},
    ):
        monkeypatch.setattr(graph.config, "RETRIEVE_PARALLEL", True)
        graph._clear_embedding_cache()
        par = graph.retrieve_context("等價性", **case)
        monkeypatch.setattr(graph.config, "RETRIEVE_PARALLEL", False)
        graph._clear_embedding_cache()
        seq = graph.retrieve_context("等價性", **case)
        assert par == seq, f"並行與循序結果不同：{case}"


def test_latest_report_slot_trigger_conditions(monkeypatch, fake_embeddings):
    # --- 最新財報席位的觸發邊界：只在「指名公司 + 財報問題」成立 ---
    # 這個席位存在的理由是顆粒度不對稱（結構化財報整季 2 塊 vs PDF 上百塊），
    # 亂插會擠掉新聞席位，故觸發條件要有守門的斷言
    # 上鎖是因為並行路徑的未採用預取會在 shutdown(wait=False) 後繼續跑完，
    # 沒鎖的話那條背景查詢可能在下一個子案例 clear() 之後才記進來，算成別人的呼叫
    latest_calls = []
    latest_lock = threading.Lock()

    def recording_search(_vector, **kwargs):
        # 一律回新 dict，模擬正式環境每次查詢都拿到新的 row：共用 fixture 若被就地
        # 寫入，殘留標記會讓最新財報席位誤判成「已放寬」而不觸發（歷史 bug，見
        # MAINTENANCE_LOG）。_relax_doc_type 現已回傳複本，這裡維持隔離當防呆。
        def fresh(d):
            return {k: v for k, v in d.items() if k != "relaxed"}

        if kwargs.get("latest_source_only"):
            with latest_lock:
                latest_calls.append(kwargs)
            return [fresh(LATEST)]
        if kwargs.get("doc_type") == "news":
            return [fresh(COMPANY_NEWS)]
        return [fresh(REPORT)]

    monkeypatch.setattr(graph, "similarity_search", recording_search)
    for parallel in (True, False):
        monkeypatch.setattr(graph.config, "RETRIEVE_PARALLEL", parallel)
        # 新聞問題不插財報席位
        with latest_lock:
            latest_calls.clear()
        graph._clear_embedding_cache()
        out = graph.retrieve_context("AAPL 新聞", company="AAPL", doc_type="news")
        with latest_lock:
            assert latest_calls == [], f"新聞問題不該查最新財報（parallel={parallel}）"
        assert all(d["id"] != 6 for d in out)

        # doc_type 為 None（意圖不明）同樣不插，否則會把財報硬塞進泛用查詢
        with latest_lock:
            latest_calls.clear()
        graph._clear_embedding_cache()
        graph.retrieve_context("AAPL 怎麼樣", company="AAPL", doc_type=None)
        with latest_lock:
            assert latest_calls == [], f"doc_type 未指定不該查最新財報（parallel={parallel}）"

        # 沒有 company 就無從定義「最新一期」（SQL 子查詢依 company 取 max）
        with latest_lock:
            latest_calls.clear()
        graph._clear_embedding_cache()
        graph.retrieve_context("大盤財報", company=None, doc_type="financial_report")
        with latest_lock:
            assert latest_calls == [], f"無 company 不該查最新財報（parallel={parallel}）"

        # 財報問題則必須查，且帶上同一個 company/doc_type
        with latest_lock:
            latest_calls.clear()
        graph._clear_embedding_cache()
        graph.retrieve_context("AAPL 最新財報", company="AAPL", doc_type="financial_report")
        with latest_lock:
            assert len(latest_calls) == 1, f"財報問題應查最新財報（parallel={parallel}）"
            assert latest_calls[0]["company"] == "AAPL"
            assert latest_calls[0]["doc_type"] == "financial_report"


def test_latest_report_slot_dedup_and_cap(monkeypatch, fake_embeddings):
    def _fresh(d):
        return {k: v for k, v in d.items() if k != "relaxed"}

    # 最新一期的 chunk 已在主結果裡時不得重複（去重靠 id）
    def overlapping_search(_vector, **kwargs):
        if kwargs.get("latest_source_only"):
            return [_fresh(REPORT)]  # 與主檢索同一筆
        if kwargs.get("doc_type") == "news":
            return [_fresh(COMPANY_NEWS)]
        return [_fresh(REPORT)]

    monkeypatch.setattr(graph, "similarity_search", overlapping_search)
    out = graph.retrieve_context("AAPL 重疊", company="AAPL", doc_type="financial_report")
    assert [d["id"] for d in out].count(1) == 1, "最新財報與主結果重疊時不該重複列出"

    # 席位上限為 _LATEST_REPORT_K：撈回一大批也只插前幾塊，不吃掉其他素材的名額
    many = [dict(LATEST, id=100 + i) for i in range(6)]

    def flooding_search(_vector, **kwargs):
        if kwargs.get("latest_source_only"):
            return [dict(d) for d in many]
        if kwargs.get("doc_type") == "news":
            return [_fresh(COMPANY_NEWS)]
        return [_fresh(REPORT)]

    monkeypatch.setattr(graph, "similarity_search", flooding_search)
    graph._clear_embedding_cache()
    out = graph.retrieve_context("AAPL 洪水", company="AAPL", doc_type="financial_report")
    inserted = [d["id"] for d in out if d["id"] >= 100]
    assert inserted == [100, 101], f"席位應上限 {graph._LATEST_REPORT_K} 塊，實得 {inserted}"


def test_embedding_cache_disabled(monkeypatch, fake_embeddings):
    # --- 快取關閉（EMBEDDING_CACHE_*=0）：.env.example 明文承諾的對外契約 ---
    monkeypatch.setattr(graph, "similarity_search", _stable_search)
    for size, ttl in ((0, 900), (256, 0)):
        graph._clear_embedding_cache()
        monkeypatch.setattr(graph.config, "EMBEDDING_CACHE_MAX_ENTRIES", size)
        monkeypatch.setattr(graph.config, "EMBEDDING_CACHE_TTL_SECONDS", ttl)
        before = len(fake_embeddings.calls)
        graph._embed_query_cached("關閉快取")
        graph._embed_query_cached("關閉快取")
        assert len(fake_embeddings.calls) - before == 2, f"快取應關閉：size={size} ttl={ttl}"
        assert graph._embed_query_cached("關閉快取")[1] is False


def test_embed_failure_not_cached(monkeypatch):
    # --- embed 失敗不得寫進快取，否則後續會一直拿到壞向量 ---
    class _Boom:
        def __init__(self):
            self.calls = 0

        def embed_query(self, question):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("ollama 掛了")
            return [7.0, 8.0]

    monkeypatch.setattr(graph, "embeddings", _Boom())
    graph._clear_embedding_cache()
    with pytest.raises(RuntimeError):
        graph._embed_query_cached("會炸的問題")
    assert graph._embed_query_cached("會炸的問題") == ([7.0, 8.0], False), "失敗不該留下快取項"


def test_primary_search_exception_propagates(monkeypatch, fake_embeddings):
    # 主檢索失敗同樣要傳出
    def primary_explodes(_vector, **kwargs):
        if kwargs.get("latest_source_only"):
            return []
        if kwargs.get("doc_type") == "financial_report":
            raise RuntimeError("主檢索失敗")
        return []

    monkeypatch.setattr(graph, "similarity_search", primary_explodes)
    with pytest.raises(RuntimeError, match="主檢索失敗"):
        graph.retrieve_context("主檢索爆炸", company="AAPL", doc_type="financial_report")


# --- 指名季度檢索 ---
QUARTER_SOURCES = [
    "TWSE-API:2330:114Q2", "data/202502_2330_AI1.pdf",
    "TWSE-API:2330:115Q2", "data/202602_2330_AI1.pdf", "data/202601_2330_AI1.pdf",
]
API_DOC = {"id": 10, "source": "TWSE-API:2330:115Q2", "doc_type": "financial_report"}
PDF_DOC = {"id": 11, "source": "data/202602_2330_AI1.pdf", "doc_type": "financial_report"}


@pytest.fixture
def quarter_db(monkeypatch, fake_embeddings):
    calls = {"list": [], "search": []}

    def fake_list(doc_type, company):
        calls["list"].append((doc_type, company))
        return [{"source": s} for s in QUARTER_SOURCES]

    def fake_search(_vector, **kwargs):
        calls["search"].append(kwargs)
        if kwargs.get("doc_type") == "news":
            return [COMPANY_NEWS]
        if kwargs.get("latest_source_only"):
            return [LATEST]
        if not kwargs.get("sources"):
            return [REPORT]
        return [d for d in (PDF_DOC, API_DOC) if d["source"] in kwargs["sources"]]

    monkeypatch.setattr(graph, "list_sources", fake_list)
    monkeypatch.setattr(graph, "similarity_search", fake_search)
    monkeypatch.setattr(graph, "statement_chunks", lambda sources: [])
    return calls


def test_named_quarter_only_that_quarter(quarter_db):
    out = graph.retrieve_context("2330 2026 Q2 EPS", company="2330", doc_type="financial_report")
    # TWSE-API 席位在最前、與主結果去重、補新聞、沒有最新財報席位
    assert [d["id"] for d in out] == [10, 11, 2]
    assert not any(c.get("latest_source_only") for c in quarter_db["search"])
    assert quarter_db["search"][0]["sources"] == ["TWSE-API:2330:115Q2", "data/202602_2330_AI1.pdf"]


def test_named_quarter_without_year_takes_latest(quarter_db):
    graph.retrieve_context("台積電第二季毛利", company="2330", doc_type="financial_report")
    assert quarter_db["search"][0]["sources"] == ["TWSE-API:2330:115Q2", "data/202602_2330_AI1.pdf"]


def test_named_quarter_missing_falls_back(quarter_db):
    out = graph.retrieve_context("2330 2024 Q2 EPS", company="2330", doc_type="financial_report")
    assert [d["id"] for d in out] == [6, 1, 2]
    assert not any(c.get("sources") for c in quarter_db["search"])


@pytest.mark.parametrize("question, kwargs", [
    ("AAPL 2026 Q2 新聞", {"company": "AAPL", "doc_type": "news"}),
    ("AAPL 2026 Q2 EPS", {"company": "AAPL", "market": "tw"}),
    ("2330 2026 Q2 新聞", {"company": "2330", "doc_type": "news"}),
    ("2330 2026 Q2 EPS", {"company": "2330", "market": "us"}),
    ("2026 Q2 EPS", {"company": None}),
    ("2330 最新一季 EPS", {"company": "2330", "doc_type": "financial_report"}),
])
def test_named_quarter_not_applicable_skips_db(quarter_db, question, kwargs):
    graph.retrieve_context(question, **kwargs)
    assert quarter_db["list"] == []


# --- 台股科目檢索詞 ---
@pytest.mark.parametrize("question, expected", [
    ("鴻海 eps", "鴻海 每股盈餘 EPS"),
    ("鴻海的EPS多少", "鴻海的每股盈餘 EPS多少"),
    ("鴻海每股盈餘 EPS", "鴻海每股盈餘 EPS"),
    ("STEPS EPS2", "STEPS EPS2"),
    ("台積電毛利率", "台積電營業毛利 gross profit 毛利率"),
    ("台積電營業毛利率", "台積電營業毛利 gross profit 毛利率"),
    ("TSMC Gross Margin", "TSMC 營業毛利 gross profit 毛利率"),
])
def test_expand_tw_terms(question, expected):
    assert graph._expand_tw_terms(question) == expected


@pytest.mark.parametrize("company, expected", [
    ("2317", "每股盈餘 EPS"), ("AAPL", "EPS"), (None, "EPS"),
])
def test_retrieval_uses_expanded_terms_only_for_tw(monkeypatch, fake_embeddings, company, expected):
    reranked = []
    monkeypatch.setattr(graph, "similarity_search", _stable_search)
    monkeypatch.setattr(graph.config, "RERANK_URL", "http://rerank")
    monkeypatch.setattr(graph, "rerank", lambda q, docs, k: reranked.append(q) or docs)
    graph.retrieve_context("EPS", company=company, doc_type="financial_report")
    assert fake_embeddings.calls == [expected]  # 只 embed 一次
    assert reranked == [expected]


def test_named_quarter_uses_expanded_terms_and_original_qid(quarter_db, monkeypatch,
                                                            fake_embeddings, caplog):
    graph.retrieve_context("2330 2026 Q2 EPS", company="2330", doc_type="financial_report")
    assert fake_embeddings.calls == ["2330 2026 Q2 每股盈餘 EPS", "每股盈餘 EPS"]
    caplog.clear()
    with caplog.at_level("INFO", logger="graph"):
        graph.retrieve_context("2330 2024 Q2 EPS", company="2330", doc_type="financial_report")
    qids = {r.fields["qid"] for r in caplog.records if "qid" in getattr(r, "fields", {})}
    assert qids == {graph._qid("2330 2024 Q2 EPS")}


# --- 美股指名季度 ---
def _us_row(source, year, quarter, end):
    return {"source": source, "fiscal_year": year, "fiscal_quarter": quarter,
            "period_end": dt.date.fromisoformat(end)}


US_ROWS = [
    _us_row("SEC-XBRL:NVDA:a3", 2027, 3, "2026-10-25"),
    _us_row("EDGAR:NVDA:a3", 2027, 3, "2026-10-25"),
    _us_row("EDGAR:NVDA:a2", 2027, 2, "2026-07-26"),
    _us_row("EDGAR:NVDA:b2", 2026, 2, "2025-07-27"),
    {"source": "EDGAR:NVDA:old", "fiscal_year": None, "fiscal_quarter": None, "period_end": None},
]


@pytest.fixture
def us_db(monkeypatch, fake_embeddings):
    calls = {"search": [], "statement": []}
    xbrl = {"id": 20, "source": "SEC-XBRL:NVDA:a3", "doc_type": "financial_report"}
    text = {"id": 21, "source": "EDGAR:NVDA:a3", "doc_type": "financial_report"}
    table = {"id": 22, "source": "EDGAR:NVDA:a3", "doc_type": "financial_report"}

    def fake_search(_vector, **kwargs):
        calls["search"].append(kwargs)
        if kwargs.get("doc_type") == "news":
            return []
        if kwargs.get("sources") == ["SEC-XBRL:NVDA:a3"]:
            return [xbrl]
        return [text, xbrl]

    def fake_statement(sources):
        calls["statement"].append(sources)
        return [table, text]

    monkeypatch.setattr(graph, "list_sources", lambda doc_type, company: US_ROWS)
    monkeypatch.setattr(graph, "similarity_search", fake_search)
    monkeypatch.setattr(graph, "statement_chunks", fake_statement)
    return calls


def test_us_named_quarter_fixed_seats_and_dedupe(us_db):
    out = graph.retrieve_context("NVDA FY2027 Q3 營收", company="NVDA", market="us",
                                 doc_type="financial_report")
    assert [d["id"] for d in out] == [20, 22, 21]  # XBRL、損益表、排序結果，依 id 去重
    assert us_db["statement"] == [["SEC-XBRL:NVDA:a3", "EDGAR:NVDA:a3"]]


@pytest.mark.parametrize("question, sources, missing", [
    ("NVDA 第二季", ["EDGAR:NVDA:a2"], []),
    ("NVDA FY2026 Q3", [], [(2026, 3)]),
    ("NVDA FY2027 Q2 和 FY2026 Q3", ["EDGAR:NVDA:a2"], [(2026, 3)]),
])
def test_us_resolve_quarters(us_db, question, sources, missing):
    assert graph._resolve_quarters(question, "NVDA")[:2] == (sources, missing)


@pytest.mark.parametrize("today, year", [("2026-12-26", 2027), ("2027-03-01", 2028)])
def test_us_this_year_is_fiscal_year(us_db, monkeypatch, today, year):
    # 最新一期 FY2027 Q3 期末 2026-10-25，估 FY2027 結束於 2027-01-25
    class _Date(dt.date):
        @classmethod
        def today(cls):
            return cls.fromisoformat(today)

    monkeypatch.setattr(graph.dt, "date", _Date)
    _, missing, _ = graph._resolve_quarters("NVDA 今年第一季", "NVDA")
    assert missing == [(year, 1)]


def test_quarter_note(us_db):
    state = {"question": "NVDA FY2026 Q3 營收", "companies": ["NVDA"]}
    assert graph._period_gaps(state, "zh")[0] == (
        "庫內沒有 NVDA FY2026 Q3 的財報，以下引自其他期間的資料。庫內有：FY2027 Q3（截至 2026-10-25）、"
        "FY2027 Q2（截至 2026-07-26）、FY2026 Q2（截至 2025-07-27）。")
    assert graph._period_gaps({**state, "market": "tw"}, "zh")[0] == ""
    assert graph._period_gaps({**state, "doc_type": "news"}, "zh")[0] == ""
    assert graph._period_gaps({**state, "question": "NVDA FY2027 Q3"}, "zh")[0] == ""
    assert graph._period_gaps({**state, "question": "NVDA 第一季"}, "en")[0].startswith(
        "No NVDA filing for Q1 is in the database")


def test_quarter_note_tw_and_empty_db(monkeypatch):
    monkeypatch.setattr(graph, "list_sources",
                        lambda doc_type, company: [{"source": "TWSE-API:2330:115Q2"}])
    state = {"question": "2024 Q2 EPS", "companies": ["2330"]}
    assert graph._period_gaps(state, "zh")[0] == (
        "庫內沒有 2330 2024 Q2 的財報，以下引自其他期間的資料。庫內有：2026 Q2。")
    monkeypatch.setattr(graph, "list_sources", lambda doc_type, company: [])
    assert graph._period_gaps(state, "zh")[0] == "庫內沒有 2330 2024 Q2 的財報，以下引自其他期間的資料。"


@pytest.mark.parametrize("question, expected", [
    ("台積電 2025 年全年營收", "2025 任何一季"),
    ("台積電 2025 營收", "2025 任何一季"),
    ("2330 2026 全年營收", "2026 全年（缺 Q4）"),
    ("2330 全年營收", "2026 全年（缺 Q4）"),
    ("2330 2024 年報", None),  # 有第 4 季就是全年數字
    ("2330 2026 上半年營收", None),
    ("2330 最新一季營收", None),
    ("2330 2026 Q2 營收", None),
])
def test_year_gap_note(monkeypatch, question, expected):
    rows = [{"source": f"TWSE-API:2330:{q}"} for q in ("113Q4", "115Q1", "115Q2", "115Q3")]
    monkeypatch.setattr(graph, "list_sources", lambda doc_type, company: rows)
    note, gaps = graph._period_gaps({"question": question, "companies": ["2330"]}, "zh")
    if expected is None:
        assert (note, gaps) == ("", {})
    else:
        assert note.startswith(f"庫內沒有 2330 {expected} 的財報") and "庫內有：2026 Q3" in note
        assert (2026, 3) in gaps["2330"]
    assert graph._period_gaps({"question": question, "companies": ["2330"],
                               "answer_shape": "news"}, "zh")[0] == ""


def test_generate_warns_on_misdated_numbers(monkeypatch):
    """已知錯誤：2025 Q2 的數字標成 Q3、2026 上半年標成 2025 上半年，數字都在來源裡。"""
    body = "2025 Q3 單季營收為 9,337.92 億元 [來源1]，2025 上半年累計為 24,044.84 億元 [來源1]。"

    class _LLM:
        def invoke(self, prompt):
            return graph.AIMessage(content=body)

    monkeypatch.setattr(graph, "_llms", lambda model: {"llm": _LLM()})
    monkeypatch.setattr(graph, "get_market_snapshots", lambda *a, **k: {})
    monkeypatch.setattr(graph, "list_sources",
                        lambda doc_type, company: [{"source": "TWSE-API:2330:115Q2"}])
    doc = {"source": "x", "content": "933,792 9,337.92 億元 24,044.84 億元", "company": "2330",
           "doc_type": "financial_report"}
    out = graph.generate({"question": "台積電 2025 年全年營收", "companies": ["2330"],
                          "lang": "zh", "model": "", "retrieved": [doc]})
    assert out["answer"].startswith("庫內沒有 2330 2025 任何一季 的財報")
    assert "期間可能標錯，請勿直接引用：9,337.92 億元、24,044.84 億元" in out["lead_note"]


@pytest.mark.parametrize("timed_out", [False, True])
def test_generate_quarter_note_and_fiscal_header(us_db, monkeypatch, timed_out):
    prompts = []

    class _LLM:
        def invoke(self, prompt):
            prompts.append(prompt)
            if timed_out:
                raise graph.httpx.ReadTimeout("x")
            return graph.AIMessage(content="答案")

    monkeypatch.setattr(graph, "_llms", lambda model: {"llm": _LLM()})
    monkeypatch.setattr(graph, "get_market_snapshots", lambda *a, **k: {})
    doc = {"source": "EDGAR:NVDA:a3", "content": "c", "company": "NVDA",
           "fiscal_year": 2027, "fiscal_quarter": 4, "period_end": "2026-10-25"}
    out = graph.generate({"question": "NVDA FY2026 Q3 營收", "companies": ["NVDA"],
                          "lang": "zh", "model": "", "retrieved": [doc]})
    note = out["quarter_note"]
    assert note.startswith("庫內沒有 NVDA FY2026 Q3")
    assert out["answer"].startswith(note) and out["answer"].count(note) == 1
    assert note in prompts[0]
    assert "FY2027 Q4，期末日 2026-10-25" in prompts[0] and "全年度" in prompts[0]


def test_statement_chunks_skips_edgar_covered_by_xbrl(monkeypatch):
    queried = []
    cursor = MagicMock()
    cursor.__enter__.return_value = cursor
    cursor.execute.side_effect = lambda sql, params: queried.append(params["sources"])
    cursor.fetchall.return_value = []
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.cursor.return_value = cursor
    monkeypatch.setattr(vectorstore, "get_connection", lambda: conn)
    vectorstore.statement_chunks(
        ["SEC-XBRL:NVDA:a3", "EDGAR:NVDA:a3", "EDGAR:NVDA:a2", "data/202602_2330_AI1.pdf"])
    assert queried == [["data/202602_2330_AI1.pdf"], ["EDGAR:NVDA:a2"]]

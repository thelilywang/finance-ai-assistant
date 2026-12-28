"""關鍵數字表：只列有把握的數字。"""
import pytest

import src.graph as graph
from src.app import _trim_for_history
from src.key_figures import render, tw_columns, us_columns

API_Q1 = "營業收入：36,422,566\n營業毛利（毛損）：18,000,000\n基本每股盈餘（元）：8.00"
API_Q2 = "營業收入：73,975,769\n營業毛利（毛損）：35,738,410\n基本每股盈餘（元，1～6 月累計）：15.86"
PDF = ("4000 營業收入 六(二十一)及七 $ 37,553,203 100 $ 31,914,363 100 $ 73,975,769 100 $ 66,936,759 100\n"
       "基本每股盈餘 $ 7.86 $ 6.00 $ 15.86 $ 12.00")
NVDA = """營業收入：115,844,000,000（USD，期間 2026-07-27~2026-10-25）
毛利：86,676,000,000（USD，期間 2026-07-27~2026-10-25）
每股盈餘（稀釋）：2.7（USD/股，期間 2026-07-27~2026-10-25）"""


def _tw(api=API_Q2, previous="", pdfs=(PDF,), quarter=2, lang="zh"):
    return tw_columns(2026, quarter, api, previous, list(pdfs), lang)


def test_tw_quarter_from_pdf():
    table = render("2379", [_tw()], True, True, "zh")
    assert "| 項目 | 2026 Q2 單季 | 2026 1～6 月累計 |" in table
    assert "| 營業收入 | 375.53 億元 | 739.76 億元 |" in table
    assert "| 營業毛利 | — | 357.38 億元 |" in table and "— 表示來源無法確認" in table
    assert "| 每股盈餘（基本） | 7.86 元 | 15.86 元 |" in table
    assert "~" not in table


@pytest.mark.parametrize("pdf, previous", [
    (PDF.replace("$ 73,975,769", "$ 73,975,760"), ""),  # 第 3 欄對不上
    (PDF, API_Q1.replace("36,422,566", "36,000,000")),  # PDF 與相減不一致
    (PDF.replace("$ 31,914,363", "$ (31,914,363)"), ""),  # 含括號負數的列
])
def test_tw_uncertain_quarter_is_blank(pdf, previous):
    single, ytd = _tw(previous=previous, pdfs=[pdf])
    assert "revenue" not in single[1] and "revenue" in ytd[1]


def test_tw_q3_subtraction_and_q1():
    api = "營業收入：100,000,000\n基本每股盈餘（元，1～9 月累計）：20.00"
    single = _tw(api, API_Q2, [], quarter=3)[0][1]
    assert single == {"revenue": (100_000_000 - 73_975_769) * 1000}  # EPS 不相減
    columns = _tw(API_Q1, pdfs=[], quarter=1)
    assert len(columns) == 1 and str(columns[0][1]["eps"]) == "8.00"


def test_us_and_english():
    table = render("NVDA", [us_columns(2027, 3, NVDA, "2026-10-25", "zh")], False, False, "zh")
    assert "FY2027 Q3（截至 2026-10-25）" in table
    assert "1,158.44 億美元" in table and "74.8%" in table and "2.7 美元" in table and "—" not in table
    no_gross = "\n".join(line for line in NVDA.split("\n") if not line.startswith("毛利"))
    table = render("GOOGL", [us_columns(2027, 3, no_gross, None, "en")], False, False, "en")
    assert "US$115,844.00 million" in table and "US$2.7" in table and "Gross" not in table
    nine_months = NVDA.replace("2026-07-27", "2026-01-26")
    assert render("NVDA", [us_columns(2027, 3, nine_months, None, "zh")], False, False, "zh") == ""


ROWS = [{"source": "TWSE-API:2379:115Q1"}, {"source": "TWSE-API:2379:115Q2"},
        {"source": "data/202602_2379_AI1.pdf"}]
STATE = {"question": "2379 營收", "companies": ["2379"]}


@pytest.fixture
def db(monkeypatch):
    texts = {"TWSE-API:2379:115Q1": API_Q1, "TWSE-API:2379:115Q2": API_Q2, "data/202602_2379_AI1.pdf": PDF}
    monkeypatch.setattr(graph, "list_sources", lambda doc_type, company: ROWS)
    monkeypatch.setattr(graph, "income_statement_texts", lambda sources: {s: texts[s] for s in sources})


def test_graph_latest_and_named(db):
    table = graph._key_figures(STATE, "zh")
    # PDF 375.53 億與相減 375.53 億一致
    assert "| 營業收入 | 375.53 億元 | 739.76 億元 |" in table
    both = graph._key_figures({**STATE, "question": "2379 Q1 和 Q2 營收"}, "zh")
    assert "2026 Q1 單季 | 2026 Q2 單季" in both
    # 存 history 時去掉表
    assert _trim_for_history(f"缺季\n\n{table}\n\n回答") == "缺季\n\n回答"


@pytest.mark.parametrize("extra", [
    {"question": "2379 2024 Q2 營收"},  # 指名季度庫內沒有
    {"question": "2379 2025 年營收"},  # 問的不是最新一季
    {"question": "2379 全年營收"},
    {"companies": ["2379", "2330"]},
    {"doc_type": "news"},
    {"answer_shape": "news"},
    {"market": "us"},
])
def test_graph_no_table(db, extra):
    assert graph._key_figures({**STATE, **extra}, "zh") == ""


def test_graph_ticker_is_not_a_year(monkeypatch):
    monkeypatch.setattr(graph, "list_sources", lambda *a: [{"source": "TWSE-API:2002:115Q2"}])
    monkeypatch.setattr(graph, "income_statement_texts", lambda sources: dict.fromkeys(sources, API_Q2))
    assert "關鍵數字（2002）" in graph._key_figures({"question": "2002 營收", "companies": ["2002"]}, "zh")


def test_graph_latest_without_structured_source_or_error(db, monkeypatch):
    monkeypatch.setattr(graph, "list_sources",
                        lambda doc_type, company: [*ROWS, {"source": "data/202603_2379_AI1.pdf"}])
    assert graph._key_figures(STATE, "zh") == ""  # 不退回較舊的一季

    def boom(*args):
        raise RuntimeError("db down")

    monkeypatch.setattr(graph, "list_sources", boom)
    assert graph._key_figures(STATE, "zh") == ""


@pytest.mark.parametrize("timed_out", [False, True])
def test_generate_puts_table_first(db, monkeypatch, timed_out):
    prompts = []

    class _LLM:
        def invoke(self, prompt):
            prompts.append(prompt)
            if timed_out:
                raise graph.httpx.ReadTimeout("x")
            return graph.AIMessage(content="單季營收 375.53 億元")

    monkeypatch.setattr(graph, "_llms", lambda model: {"llm": _LLM()})
    monkeypatch.setattr(graph, "get_market_snapshots", lambda *a, **k: {})
    monkeypatch.setattr(graph, "_period_gaps", lambda state, lang: ("缺季說明", {}))
    out = graph.generate({**STATE, "lang": "zh", "model": "", "retrieved": []})
    table = out["lead_note"]  # 照表抄的數字不會被標為找不到
    assert table.startswith("**關鍵數字（2379）**") and "⚠️" not in table
    assert out["answer"].startswith(f"缺季說明\n\n{table}\n\n") and table in prompts[0]


def test_generate_corrects_swapped_quarter(db, monkeypatch):
    """庫內兩季互相標錯：單一公司直接改成該季的值；多家公司分不出是哪家，只提醒。"""
    class _LLM:
        def invoke(self, prompt):
            return graph.AIMessage(content="2026 Q1 單季營收 375.53 億元 [來源1]。")

    monkeypatch.setattr(graph, "_llms", lambda model: {"llm": _LLM()})
    monkeypatch.setattr(graph, "get_market_snapshots", lambda *a, **k: {})
    doc = {"source": "TWSE-API:2379:115Q2", "content": "375.53 億元", "company": "2379",
           "doc_type": "financial_report"}
    one, two = (graph.generate({"question": "營收", "companies": companies, "lang": "zh", "model": "",
                                "retrieved": [doc]}) for companies in (["2379"], ["2379", "2330"]))
    assert "⚠️" not in one["lead_note"] and "375.53" not in one["body_fixes"][0][1]
    assert one["body_fixes"][0][1] in one["answer"] and one["body_fixes"][0][0] not in one["answer"]
    note = graph.t("zh", "number_fixed")
    assert one["answer"].count(note) == 1 and note not in two["answer"]
    # app 串流端：說明在免責聲明之前，沒改到就不加；存進 history 時註記要拿掉
    streamed = graph.append_disclaimer("2026 Q1 單季營收 375.53 億元 [來源1]。", "zh")
    shown = graph.apply_fixes(streamed, one["body_fixes"], "zh")
    assert shown.index(note) < shown.index(graph.t("zh", "disclaimer"))
    assert graph.apply_fixes("無關", one["body_fixes"], "zh") == "無關"
    assert "＊" in shown and "＊" not in _trim_for_history(shown)
    assert "375.53 億元（應為 2026 Q2 單季）" in two["lead_note"] and two["body_fixes"] == []

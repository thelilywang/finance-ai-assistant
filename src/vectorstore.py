"""pgvector 存取層：負責寫入 chunk 與相似度檢索。

直接用 psycopg + pgvector，不透過 langchain 的 vectorstore 包裝，
方便之後客製化 filter（例如指定公司代號、日期區間）。
"""
from __future__ import annotations

import datetime as dt

import psycopg
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool

from . import config


def _configure(conn: psycopg.Connection) -> None:
    register_vector(conn)


# open=False：延遲到第一次真的要用連線才連 DB，避免 import 這個模組就連線
# timeout：ConnectionPool 預設 30 秒會讓「DB 沒開」的降級路徑變得很慢，故調短（值見下方）
pool = ConnectionPool(
    config.DATABASE_URL,
    # max_size=6：並行檢索最多同時開 3 條（主檢索、同公司新聞、最新財報），
    # 留餘裕給同時進來的另一題；不足時 retrieve_context 記的 pool_waiting 會現形
    min_size=1, max_size=6,
    kwargs={"autocommit": True},
    configure=_configure,
    open=False,
    # 原為 2：主機吃滿時（Ollama 生成＋langfuse clickhouse 500% CPU）新建連線偶爾超過 2 秒，
    # MCP 回「couldn't get a connection after 2.00 sec」，整批檢索落空（2026-10-10 實錄三次）。
    # 平時建連 40-420ms 實測；10 秒仍遠短於一題數分鐘的總耗時，DB 真掛時多等 8 秒可接受
    timeout=10,
    # check：借出前先驗連線還活著。閒置後被斷的連線原本會直接發給請求，
    # 丟棄重建趕不上 2 秒 timeout，整批檢索落成查無資料（2026-10-10 MCP 實測兩次）
    check=ConnectionPool.check_connection,
)


def get_connection():
    """回傳池化連線的 context manager；用法與原本 `with get_connection() as conn:` 相同。"""
    pool.open()  # 已開過是 no-op
    return pool.connection()


def delete_by_source(source: str) -> None:
    """重匯同一份文件前先清掉舊 chunk，讓 ingest 可重跑（idempotent）。"""
    with get_connection() as conn:
        conn.execute("DELETE FROM doc_chunks WHERE source = %s", (source,))


def source_exists(source: str) -> bool:
    """該來源是否已入庫（讓重複掃描跳過 embedding）。"""
    with get_connection() as conn:
        cur = conn.execute("SELECT 1 FROM doc_chunks WHERE source = %s LIMIT 1", (source,))
        return cur.fetchone() is not None


def mixed_unit_sources(sources: list[str]) -> set[str]:
    """這些來源中，內文出現過「百萬元」的（同一份申報混用仟元與百萬元，見 tw_amounts）。"""
    with get_connection() as conn:
        cur = conn.execute(
            "SELECT DISTINCT source FROM doc_chunks WHERE source = ANY(%s) AND content ~ '百\\s*萬\\s*元'",
            (sources,))
        return {row[0] for row in cur.fetchall()}


def nt_thousand_sources(sources: list[str]) -> set[str]:
    """這些來源中，報表以「新台幣仟元」計、且沒有百萬元報表的（ADR 發行公司的 SEC 申報）。"""
    with get_connection() as conn:
        cur = conn.execute(
            "SELECT source FROM doc_chunks WHERE source = ANY(%s) GROUP BY source"
            " HAVING bool_or(content ~* 'in\\s+thousands\\s+of\\s+new\\s+taiwan')"
            " AND NOT bool_or(content ~* 'in\\s+millions\\s+of\\s+new\\s+taiwan')",
            (sources,))
        return {row[0] for row in cur.fetchall()}


def income_statement_texts(sources: list[str]) -> dict[str, str]:
    """這些 TWSE-API 來源的完整內文（{來源: 內文}）；算單季數字用，不受檢索有沒有撈到影響。"""
    with get_connection() as conn:
        cur = conn.execute(
            "SELECT source, string_agg(content, E'\\n' ORDER BY chunk_index) FROM doc_chunks"
            " WHERE source = ANY(%s) GROUP BY source",
            (sources,))
        return dict(cur.fetchall())


def delete_news_older_than(days: int) -> int:
    """刪除超過 days 天的新聞 chunk，回傳刪除筆數。

    只刪 doc_type='news'；財報一律保留。published_at 為 NULL 的不刪。
    """
    with get_connection() as conn:
        cur = conn.execute(
            "DELETE FROM doc_chunks WHERE doc_type = 'news'"
            " AND published_at < CURRENT_DATE - %s",
            (days,),
        )
        return cur.rowcount


def delete_threads_older_than(days: int) -> int:
    """刪除超過 days 天的對話 thread，回傳刪除筆數。

    steps/elements/feedbacks 都對 threads 設了 ON DELETE CASCADE，刪 thread 即連帶清掉。
    "createdAt" 是 TEXT（ISO 字串，Chainlit 寫入時用 `datetime.now().isoformat() + "Z"`，
    即本地時間、非 UTC），故在 Python 端用同樣格式算好 cutoff 字串再比大小——
    ISO-8601 字典序與時間序一致，能吃到索引，不能對整欄 cast 成 timestamp（索引會失效）。
    """
    cutoff = (dt.datetime.now() - dt.timedelta(days=days)).isoformat() + "Z"
    with get_connection() as conn:
        cur = conn.execute('DELETE FROM threads WHERE "createdAt" < %s', (cutoff,))
        return cur.rowcount


def insert_chunks(rows: list[dict]) -> None:
    """rows 每筆需含: source, title, doc_type, company, published_at, chunk_index, content, embedding

    切塊出處三欄（chunk_unit／chunk_size／embed_model）由本函式統一補上當下的設定值，
    呼叫端不必傳——出處記的是「這批塊實際上是怎麼切出來的」，那就是寫入當下的 config，
    交給呼叫端傳只會多一個忘記傳就靜默留白的地方。
    """
    provenance = {
        "chunk_unit": config.CHUNK_UNIT,
        "chunk_size": config.CHUNK_SIZE,
        "embed_model": config.EMBEDDING_MODEL,
        # market 不同於上面三欄：它逐筆不同（由寫入端依來源決定），這裡只給預設值，
        # 讓沒帶這個 key 的呼叫端寫入 NULL＝「市場不明」而不是整批 KeyError。
        "market": None,
        # 只有美股申報帶得出財報期間（見 periods.fiscal_period）
        "fiscal_year": None,
        "fiscal_quarter": None,
        "period_end": None,
    }
    rows = [{**provenance, **row} for row in rows]
    with get_connection() as conn, conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO doc_chunks
                (source, title, doc_type, company, published_at, chunk_index, content, embedding,
                 chunk_unit, chunk_size, embed_model, market,
                 fiscal_year, fiscal_quarter, period_end)
            VALUES
                (%(source)s, %(title)s, %(doc_type)s, %(company)s, %(published_at)s,
                 %(chunk_index)s, %(content)s, %(embedding)s,
                 %(chunk_unit)s, %(chunk_size)s, %(embed_model)s, %(market)s,
                 %(fiscal_year)s, %(fiscal_quarter)s, %(period_end)s)
            """,
            rows,
        )


_CHUNK_COLUMNS = ("id, source, title, doc_type, company, published_at, content, market,"
                  " fiscal_year, fiscal_quarter, period_end")

# 損益表辨識（Postgres ~*）：台股 PDF 找毛利列，EDGAR 找同時有營收、成本與多個金額的塊
_TW_GROSS_ROW = r"(營業毛利|gross profit)[^\n]*\d{1,3}(,\d{3})+"
_US_REVENUE = r"(revenue|net sales)"
_US_COST = r"(cost of|gross (margin|profit)|noninterest expense|total costs)"
_AMOUNT = r"\d{1,3}(,\d{3})+"


def statement_chunks(sources: list[str]) -> list[dict]:
    """這些來源的損益表塊（欄位同 similarity_search，無 similarity），給指名季度當固定席位。

    密集數字的表格常排不過文字段落。EDGAR 只在同一份申報（accession）沒有 SEC-XBRL
    來源時才取，且連前後一塊（欄名與 EPS 落在鄰塊）。
    """
    xbrl = {s.rsplit(":", 1)[-1] for s in sources if s.startswith("SEC-XBRL:")}
    pdfs = [s for s in sources if s.endswith(".pdf")]
    edgar = [s for s in sources if s.startswith("EDGAR:") and s.rsplit(":", 1)[-1] not in xbrl]
    found: list[dict] = []
    with get_connection() as conn, conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        if pdfs:
            cur.execute(
                f"SELECT DISTINCT ON (source) {_CHUNK_COLUMNS} FROM doc_chunks"  # noqa: S608  欄名為常數
                " WHERE source = ANY(%(sources)s) AND content ~* %(row)s"
                " ORDER BY source, chunk_index",
                {"sources": pdfs, "row": _TW_GROSS_ROW})
            found += cur.fetchall()
        if edgar:
            cur.execute(
                "WITH hit AS (SELECT source, min(chunk_index) AS first FROM doc_chunks"  # noqa: S608  欄名為常數
                " WHERE source = ANY(%(sources)s) AND content ~* %(revenue)s AND content ~* %(cost)s"
                " AND (SELECT count(*) FROM regexp_matches(content, %(amount)s, 'g')) >= 6"
                " GROUP BY source)"
                f" SELECT {_CHUNK_COLUMNS} FROM doc_chunks JOIN hit USING (source)"
                " WHERE chunk_index BETWEEN first - 1 AND first + 1"
                " ORDER BY source, chunk_index",
                {"sources": edgar, "revenue": _US_REVENUE, "cost": _US_COST, "amount": _AMOUNT})
            found += cur.fetchall()
    return found


def similarity_search(
    query_embedding: list[float],
    top_k: int = config.TOP_K,
    company: str | None = None,
    doc_type: str | None = None,
    news_since_days: int | None = None,
    latest_source_only: bool = False,
    market: str | None = None,
    sources: list[str] | None = None,
) -> list[dict]:
    """回傳最相似的 chunk，附上 source 供引用。

    news_since_days 有值時只限縮新聞的日期（財報不受影響）；
    published_at 為 NULL 的新聞在此條件下會被排除，可接受。

    latest_source_only=True 只在「該 company 最新 published_at 的那些來源」裡做相似度排序。
    用途是財報檢索的期間維度：結構化來源把整季壓成 2 塊密集數字、PDF 來源散成上百塊
    自然語言，問「最新財報」時舊 PDF 靠塊數多穩定勝出（2330 實測 Q2 那兩塊排在第 242
    名，TOP_K=5 永遠撈不到）。限定在最新那批之內排序即繞過這個顆粒度偏差。
    需與 company 併用；published_at 為 NULL 的來源不參與（無期間可比）。

    market 限定市場別（'tw'/'us'），market 為 NULL 的塊會一併排除（見下方註解）。
    指定了 company 時市場已由 company 鎖定，再傳 market 是多餘的；這個參數真正的
    用途是沒有 company 的查詢——「美股醫藥有哪些標的」這類問句過去無從過濾，
    只能靠語意相似度，結果撈回台股大盤新聞。

    sources 有值時只在這些來源裡排序（指名季度的檢索用）。
    """
    filters = []
    params: dict = {"embedding": query_embedding, "top_k": top_k}

    if company:
        filters.append("company = %(company)s")
        params["company"] = company
    if doc_type:
        filters.append("doc_type = %(doc_type)s")
        params["doc_type"] = doc_type
    if market:
        # 市場不明（market IS NULL）的塊一律排除，不是放行：問美股卻收到台股大盤
        # 就是這樣來的。留白的塊多半是認不出市場的市場新聞，拿它填版面等於用
        # 不相干的素材回答，比少給幾筆更糟。要放行得由呼叫端不傳 market。
        filters.append("market = %(market)s")
        params["market"] = market
    if sources:
        filters.append("source = ANY(%(sources)s)")
        params["sources"] = sources
    if news_since_days is not None:
        filters.append(
            "(doc_type != 'news' OR published_at >= CURRENT_DATE - %(news_since_days)s)"
        )
        params["news_since_days"] = news_since_days
    if latest_source_only:
        # 同一天可能有多個來源（2454 實測同日兩份 PDF、台股結構化與 PDF 亦可能同日），
        # 故比對「最新日期」而非單一 source。子查詢吃既有的 (company, doc_type) 條件，
        # 不另外放寬，否則會把新聞日期拿來當財報的最新期。
        filters.append(
            "published_at = (SELECT max(published_at) FROM doc_chunks s"
            "  WHERE s.company = %(company)s"
            "    AND (%(doc_type)s IS NULL OR s.doc_type = %(doc_type)s))"
        )
        params.setdefault("doc_type", doc_type)

    where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""

    sql = f"""
        SELECT {_CHUNK_COLUMNS},
               1 - (embedding <=> %(embedding)s::vector) AS similarity
        FROM doc_chunks
        {where_clause}
        ORDER BY embedding <=> %(embedding)s::vector
        LIMIT %(top_k)s
    """  # noqa: S608  where_clause 只由本函式內的常數片段組成，使用者值全走 params 參數化

    with get_connection() as conn, conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def list_sources(doc_type: str | None = None, company: str | None = None) -> list[dict]:
    """列出庫內來源與各自狀態，供重跑前選取與缺口盤點。

    source_exists() 只答得出單一來源在不在；要問「有哪些來源」「哪一軌整個沒進來」
    在此之前只能臨時手打 SQL，沒有可重複執行的東西。

    chunk_unit/chunk_size/embed_model 取每個來源的任一值：同一次 ingest 寫入的塊
    設定相同，混值代表該來源跨過設定變更，留給重跑後的對照報表處理。
    """
    sql = """
        SELECT source,
               split_part(source, ':', 1) AS prefix,
               doc_type, company, published_at,
               count(*) AS chunks,
               min(chunk_unit) AS chunk_unit,
               min(chunk_size) AS chunk_size,
               min(embed_model) AS embed_model,
               min(fiscal_year) AS fiscal_year,
               min(fiscal_quarter) AS fiscal_quarter,
               min(period_end) AS period_end
        FROM doc_chunks
        WHERE (%s::text IS NULL OR doc_type = %s)
          AND (%s::text IS NULL OR company = %s)
        GROUP BY source, doc_type, company, published_at
        ORDER BY doc_type, company NULLS LAST, source
    """
    with get_connection() as conn:
        cur = conn.execute(sql, (doc_type, doc_type, company, company))
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]

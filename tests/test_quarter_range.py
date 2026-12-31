"""「每一季」「上半年」「季增」要用到哪些季度，以及缺的季度補抓。"""
import datetime as dt
from decimal import Decimal

import pytest

from src import graph, update
from src.number_check import fix_adr_eps, fix_swapped
from src.periods import asked_quarters
from src.tw_amounts import annotate_adr

KEYS = [(2026, 1), (2026, 2), (2026, 3)]


@pytest.mark.parametrize("question, asked, compared", [
    ("台積電 2026 年每一季營收", KEYS, []),
    ("2454 2026 各季毛利率趨勢？", KEYS, []),
    ("台積電 2026 上半年營收和毛利率？", [(2026, 2)], []),
    ("台達電 2026 前三季營收？", [(2026, 3)], []),
    ("台達電 2026 Q3 營收季增和年增各多少？", [(2026, 3)], [(2026, 2), (2025, 3)]),
    ("台達電營收季增多少？", [], [(2026, 2)]),
    ("台達電 2026 Q1 季增？", [(2026, 1)], [(2025, 4)]),
    ("台達電 Q3 營收？", [(2026, 3)], []),
    ("台達電 2025 Q3 營收？", [(2025, 3)], []),
    ("台達電營收如何？", [], []),
    ("台達電預估下一季營收季增多少？", [], []),
])
def test_asked_quarters(question, asked, compared):
    assert asked_quarters(question, "2308", KEYS) == (asked, compared)


def _sources(monkeypatch, *names):
    monkeypatch.setattr(graph, "list_sources", lambda *a: [{"source": s} for s in names])


@pytest.mark.parametrize("question, expected", [
    ("2330 2026 Q2 毛利率？", [(2026, 1)]),  # 單季要靠前一季相減；只有 PDF 不算有
    ("2330 營收？", []),
    ("2330 2025 全年營收？", [(2025, 4), (2025, 3)]),
    ("2330 2099 Q1 營收？", []),  # 還沒到的季度不抓
])
def test_quarters_to_fetch(monkeypatch, question, expected):
    monkeypatch.setattr(graph, "_backfill_failed", {})
    _sources(monkeypatch, "data/202601_2330_AIA.pdf", "TWSE-API:2330:115Q2", "TWSE-API:2330:115Q3")
    assert graph._quarters_to_fetch(question, "2330") == expected


def test_fill_quarters_remembers_failure_and_never_raises(monkeypatch):
    monkeypatch.setattr(graph, "_backfill_failed", {})
    _sources(monkeypatch, "TWSE-API:2330:115Q2")
    calls = []
    monkeypatch.setattr(update, "fetch_mops_quarter",
                        lambda *a: calls.append(a) or update.FetchResult(False, "x"))
    state = {"question": "2330 2026 Q2 毛利率？", "companies": ["2330"], "market": "tw"}
    assert graph.fill_quarters(state) is state
    graph.fill_quarters(state)
    assert calls == [("2330", 2026, 1)]
    assert graph._backfill_failed == {("2330", 2026, 1): dt.date.today()}
    monkeypatch.setattr(graph, "list_sources", lambda *a: 1 / 0)
    assert graph.fill_quarters(state) is state


PAGE = """<table><tr><th>公司代號</th><th>公司名稱</th><th>利息淨收益</th></tr><tr><td>2881</td><td>富邦金</td><td>5</td></tr></table>
<table><tr><th>公司代號</th><th>公司名稱</th><th>營業收入</th><th>停業單位損益</th><th>營業毛利（毛損）</th><th>基本每股盈餘（元）</th></tr>
<tr><td>2330</td><td>台積電</td><td>1,134,103,440</td><td>--</td><td>751,295,421</td><td>22.08</td></tr></table>"""


def test_fetch_mops_quarter(monkeypatch):
    class _Resp:
        content = PAGE.encode()

        def raise_for_status(self):
            pass

    saved = {}
    monkeypatch.setattr(update.requests, "post", lambda *a, **k: _Resp())
    monkeypatch.setattr(update, "ingest_text", lambda text, **k: saved.update(k, text=text))
    assert update.fetch_mops_quarter("2330", 2026, 1).ok
    assert saved["source"] == "TWSE-API:2330:115Q1"
    assert "營業收入：1,134,103,440\n營業毛利（毛損）：751,295,421" in saved["text"] and "--" not in saved["text"]
    assert not update.fetch_mops_quarter("9999", 2026, 1).ok


def test_table_shows_growth_and_every_quarter(monkeypatch):
    _sources(monkeypatch, *(f"TWSE-API:2308:115Q{q}" for q in (1, 2, 3)))
    totals = {1: 100, 2: 250, 3: 450}
    monkeypatch.setattr(graph, "income_statement_texts", lambda s: {
        f"TWSE-API:2308:115Q{q}": f"營業收入：{v},000,000\n營業毛利（毛損）：{v // 2},000,000" for q, v in totals.items()})
    table = graph._build_key_figures("2308 2026 Q3 營收季增多少？", "2308", "zh")
    assert "營收季增率（2026 Q3 較 2026 Q2）：+33.3%" in table
    table = graph._build_key_figures("2308 2026 每一季營收", "2308", "zh")
    assert "| 項目 | 2026 Q1 單季 | 2026 Q2 單季 | 2026 Q3 單季 | 2026 1～9 月累計 |" in table


def test_cumulative_margin_written_as_single_quarter_is_flagged():
    columns = {(2026, 2): [("2026 Q2 單季", {"revenue": Decimal(10**12)}),
                           ("2026 1～6 月累計", {"revenue": Decimal(2 * 10**12), "margin": Decimal("67.0")})]}
    available = {(2026, 2): None}
    wrong = fix_swapped("2026 Q2 單季毛利率為 67.0%。", available, columns)
    assert wrong == ([], [("67.0%", "2026 1～6 月累計")])
    assert fix_swapped("2026 Q2 財報的 1～6 月累計毛利率為 67.0%。", available, columns) == ([], [])


def test_adr_filing_units_and_eps_currency():
    text = ("(In Thousands of New Taiwan Dollars) NET REVENUE $    1,494,243,284 100 GROSS PROFIT 992,378,650 66 "
            "shares outstanding (in thousands) 25,932,370 Net income $ 706,562,000 (US$ 1,146,613)")
    assert annotate_adr(text, "zh") == (
        "(金額為新台幣，已換算成億元) NET REVENUE 新台幣 14,942.43 億元 100 GROSS PROFIT 新台幣 9,923.79 億元 66 "
        "shares outstanding (in thousands) 25,932,370 Net income 新台幣 7,065.62 億元 (US$ 1,146,613)")
    filing = ["Basic earnings per share $ 29.43 $ 17.44"]
    answer = "EPS 為 29.43 美元，ADR 每股 4.60 美元"
    assert fix_adr_eps(answer, filing, ["actual 4.60"], "zh") == [("29.43 美元", "新台幣 29.43 元（每普通股）＊")]
    assert fix_adr_eps(answer, filing, ["price 29.43"], "zh") == []

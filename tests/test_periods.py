import datetime as dt

import pytest

from src.periods import fix_periods, named_quarters, source_quarter, strip_quarters

SOURCE = ("In the second quarter of fiscal 2027, AI orders totaled $60.9 billion, bringing "
          "trailing-12-month bookings to $131.7 billion, while backlog reached $95 billion.")


@pytest.mark.parametrize("answer, expected", [
    ("- 過去 12 個月 AI 訂單總額達 609 億美元，累計預訂金額（backlog）達到 950 億美元 [來源3]。",
     "- 單季 AI 訂單總額達 609 億美元，累計預訂金額（backlog）達到 950 億美元 [來源3]。"),
    ("過去 12 個月（Trailing-12-month）AI 伺服器訂單總額達 609 億美元，且庫存上升",
     "單季AI 伺服器訂單總額達 609 億美元，且庫存上升"),
    ("累計 12 個月 AI 訂單達 609 億美元", "單季 AI 訂單達 609 億美元"),
    ("Trailing-12-month AI orders reached $60.9 billion.",
     "single-quarter AI orders reached $60.9 billion."),
])
def test_fixes_wrong_label(answer, expected):
    assert fix_periods(answer, [SOURCE]) == expected
    assert fix_periods(expected, [SOURCE]) == expected


@pytest.mark.parametrize("answer", [
    "財年 2027 第二季 AI 訂單為 609 億美元，近 12 個月累計訂單為 1317 億美元",
    "過去 12 個月累計預訂量達 1,317 億美元",
    "過去 12 個月訂單達 1,609 億美元",
])
def test_correct_answer_unchanged(answer):
    assert fix_periods(answer, [SOURCE]) == answer


@pytest.mark.parametrize("content", [
    "Revenue was $60.9 billion.",
    "In the second quarter, AI orders were $60.9 billion. Trailing-12-month bookings were $131.7 billion.",
])
def test_no_matching_source_unchanged(content):
    answer = "過去 12 個月 AI 訂單達 609 億美元"
    assert fix_periods(answer, [content]) == answer


LAST_YEAR = dt.date.today().year - 1


@pytest.mark.parametrize("question, expected", [
    ("2330 2026 Q2 EPS", [(2026, 2)]),
    ("2026Q2 毛利率", [(2026, 2)]),
    ("鴻海 115 年第 2 季每股盈餘", [(2026, 2)]),
    ("台積電 2026 年第一季 EPS？", [(2026, 1)]),
    ("鴻海第二季毛利", [(None, 2)]),
    ("TSMC Q2 2026 gross margin", [(2026, 2)]),
    ("second quarter of 2025 revenue", [(2025, 2)]),
    ("去年第三季營收", [(LAST_YEAR, 3)]),
    ("Q3 last year revenue", [(LAST_YEAR, 3)]),
    ("2026 Q1 和 Q3 營收", [(2026, 1), (2026, 3)]),
    ("2026 Q2 EPS，Q2 2026", [(2026, 2)]),
    ("前三季營收", []),
    ("近兩季毛利率", []),
    ("最新一季 EPS", []),
    ("2Q26 guidance", []),
])
def test_named_quarters(question, expected):
    assert named_quarters(question, "2330") == expected


def test_named_quarters_company_code_looks_like_year():
    assert named_quarters("2027 Q2 EPS", "2027") == [(None, 2)]
    assert named_quarters("2027 2026 Q2 EPS", "2027") == [(2026, 2)]


@pytest.mark.parametrize("source, expected", [
    ("TWSE-API:2330:115Q2", (2026, 2)),
    ("data/202602_2330_AI1.pdf", (2026, 2)),
    ("202601_2330_AI1.pdf", (2026, 1)),
    ("data/annual_report.pdf", None),
    ("https://example.com/news", None),
])
def test_source_quarter(source, expected):
    assert source_quarter(source) == expected


@pytest.mark.parametrize("question, expected", [
    ("2330 2026 Q2 EPS", "EPS"),
    ("台積電 2026 年第一季 eps？", "台積電 eps"),
    ("台積電 2026 Q2 營收", "台積電 營收"),
    ("2330 Q2", "2330 Q2"),
])
def test_strip_quarters(question, expected):
    assert strip_quarters(question, "2330") == expected

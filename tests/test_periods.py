import datetime as dt

import pytest

from src.periods import (
    fiscal_period, fix_periods, named_quarters, named_years, source_quarter, strip_quarters,
)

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


@pytest.mark.parametrize("report_date, year_end, expected", [
    ("2026-10-25", "0131", (2027, 3)),
    ("2026-04-26", "0131", (2027, 1)),
    ("2026-03-28", "0925", (2026, 2)),
    ("2026-06-27", "0925", (2026, 3)),
    ("2026-07-31", "0129", (2027, 2)),
    ("2026-06-30", "0331", (2027, 1)),
    ("2026-09-30", "0630", (2027, 1)),
    ("2026-03-31", "0630", (2026, 3)),
    ("2026-06-28", "1231", (2026, 2)),
    ("2027-01-31", "0131", (2027, 4)),  # 52/53 週制：期末日超過名目結束日
    ("2027-01-03", "1231", (2026, 4)),  # 同上，跨到次年
])
def test_fiscal_period_computed(report_date, year_end, expected):
    assert fiscal_period("10-Q", report_date, year_end) == {
        "fiscal_year": expected[0], "fiscal_quarter": expected[1],
        "period_end": dt.date.fromisoformat(report_date)}


def test_fiscal_period_official_values_win():
    out = fiscal_period("10-K", "2026-06-30", None, fy="2025", fp="FY")
    assert (out["fiscal_year"], out["fiscal_quarter"]) == (2025, 4)
    out = fiscal_period("10-Q", "2026-06-30", "1231", fy=2027, fp="Q1")
    assert (out["fiscal_year"], out["fiscal_quarter"]) == (2027, 1)


@pytest.mark.parametrize("form, report_date, year_end", [
    ("424B4", "2026-06-30", "1231"), ("10-Q", "", "1231"), ("10-Q", None, "1231"),
    ("10-Q", "2026-06-30", None), ("10-Q", "2026-06-30", "xx"),
])
def test_fiscal_period_unknown(form, report_date, year_end):
    assert fiscal_period(form, report_date, year_end) == {}


@pytest.mark.parametrize("question, expected", [
    ("NVDA FY2027 Q3", [(2027, 3)]),
    ("NVDA FY27 Q3", [(2027, 3)]),
    ("NVDA Q3 FY2027", [(2027, 3)]),
    ("NVDA Q3 FY27", [(2027, 3)]),
    ("NVDA 2027 財年第三季", [(2027, 3)]),
    ("NVDA 2027 會計年度第 3 季", [(2027, 3)]),
    ("NVDA fiscal 2027 third quarter", [(2027, 3)]),
    ("NVDA third quarter of fiscal 2027", [(2027, 3)]),
    ("NVDA third quarter of fiscal year 2027", [(2027, 3)]),
    ("NVDA 27 Q3", [(None, 3)]),  # 兩位數年度只認 FY 後的
])
def test_named_fiscal_quarters(question, expected):
    assert named_quarters(question, "NVDA") == expected


def test_named_quarters_relative_to_given_year():
    assert named_quarters("今年第二季", "NVDA", this_year=2027) == [(2027, 2)]
    assert named_quarters("Q2 last year", "NVDA", this_year=2027) == [(2026, 2)]


@pytest.mark.parametrize("question", [
    "FY27 Q3 營收", "Q3 FY2027 營收", "2027 財年第三季 營收", "fiscal 2027 third quarter 營收",
    "third quarter of fiscal year 2027 營收",
])
def test_strip_fiscal_quarters(question):
    assert strip_quarters(question, "NVDA") == "營收"


@pytest.mark.parametrize("question, expected", [
    ("台積電 2025 年全年營收是多少？", [(2025, True)]),
    ("台積電 114 年營收", [(2025, True)]),
    ("NVDA FY2025 annual revenue", [(2025, True)]),
    ("去年營收多少", [(LAST_YEAR, True)]),
    ("全年營收", [(None, True)]),
    ("2025 上半年營收", [(2025, False)]),
    ("今年營收表現", []),
    ("今年全年營收", [(LAST_YEAR + 1, True)]),
    ("2025 Q2 營收", []),
    ("最新一季營收比去年成長多少", []),
    ("今年和去年全年營收", [(LAST_YEAR + 1, True), (LAST_YEAR, True)]),
    ("去年同期營收", []),
    ("2025 年 8 月營收", []),
    ("2026 Q3 營收較 2025 年增多少", []),
    ("2026 全年營收展望", []),
    ("2330 EPS", []),
])
def test_named_years(question, expected):
    assert named_years(question, "2330") == expected


def test_named_years_company_code_looks_like_year():
    assert named_years("2002 營收", "2002") == []

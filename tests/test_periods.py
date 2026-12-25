import pytest

from src.periods import fix_periods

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

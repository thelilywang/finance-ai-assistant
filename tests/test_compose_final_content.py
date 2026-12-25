"""_compose_final_content：串流半截內容 + 逾時說明 + 免責聲明的組字串。"""
from src.app import _compose_final_content
from src.graph import append_disclaimer
from src.i18n import t


def test_partial_and_timed_out_keeps_partial_with_notice_and_disclaimer():
    out = _compose_final_content("半截內容", "逾時文案", True, "zh")
    assert out.startswith("半截內容")
    assert t("zh", "generate_timeout_partial") in out
    assert out == append_disclaimer("半截內容\n\n" + t("zh", "generate_timeout_partial"), "zh")
    assert out.index("半截內容") < out.index(t("zh", "generate_timeout_partial"))


def test_partial_not_timed_out_unchanged():
    assert _compose_final_content("完整回答", "x", False, "en") == append_disclaimer("完整回答", "en")


def test_empty_stream_uses_answer():
    assert _compose_final_content("", "answer", True, "zh") == "answer"
    assert _compose_final_content("", "answer", False, "zh") == "answer"


def test_partial_truncated_gets_notice():
    out = _compose_final_content("半截內容", "x", False, "zh", truncated=True)
    assert out == append_disclaimer("半截內容\n\n" + t("zh", "generate_truncated"), "zh")


def test_quarter_note_prepended_once():
    out = _compose_final_content("串流內容", "缺季說明\n\n串流內容", False, "zh", quarter_note="缺季說明")
    assert out == append_disclaimer("缺季說明\n\n串流內容", "zh")
    # 沒有串流時 answer 本身已帶說明，不再加一次
    assert _compose_final_content("", "缺季說明\n\nx", False, "zh",
                                  quarter_note="缺季說明").count("缺季說明") == 1


def test_number_note_after_quarter_note():
    out = _compose_final_content("串流內容", "x", False, "zh", quarter_note="缺季", number_note="核對")
    assert out == append_disclaimer("缺季\n\n核對\n\n串流內容", "zh")
    assert _compose_final_content("", "核對\n\nx", False, "zh", number_note="核對").count("核對") == 1

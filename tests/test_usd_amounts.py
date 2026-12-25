"""英文金額的中文單位換算標註。"""
import pytest
from langchain_core.messages import AIMessage

import src.config as _cfg
import src.graph as _g
from src.usd_amounts import annotate_usd

NEWS = "https://news.example.com/a"


@pytest.mark.parametrize("text, note", [
    ("$40.2 billion", "（402 億美元）"),
    ("US$40.2 billion", "（402 億美元）"),
    ("$44.6-$45.8 billion", "（446 至 458 億美元）"),
    ("$2.055 – 2.085 billion", "（20.55 至 20.85 億美元）"),
    ("$625 to $645 million", "（6.25 至 6.45 億美元）"),
    ("$1.2B", "（12 億美元）"),
    ("$3bn", "（30 億美元）"),
    ("$45 million", "（4,500 萬美元）"),
    ("$45mn", "（4,500 萬美元）"),
    ("$5-billion", "（50 億美元）"),
    ("$1.5 trillion", "（1.5 兆美元）"),
    ("$123.456789 billion", "（1,234.56789 億美元）"),  # 不四捨五入
    ("NT$1,134.10 billion", "（新台幣 1.1341 兆元）"),
    ("T$1.27 trillion", "（新台幣 1.27 兆元）"),
    ("NT $40 billion", "（新台幣 400 億元）"),
])
def test_converted(text, note):
    assert annotate_usd(text, NEWS, "zh") == text + note


@pytest.mark.parametrize("text", [
    "$530 price", "$530 to buy", "$100 T-shirt",
    "HK$5 billion", "CA$1.2b", "C$40 million", "A$3 billion", "S$2 billion",
    "HK$5-$6 billion", "C$40 to C$45 million",
    "$40.2 billion（402 億美元）", "$40.2 billion (約 402 億美元)",
    "NT$1 billion（新台幣 10 億元）",
])
def test_left_untouched(text):
    assert annotate_usd(text, NEWS, "zh") == text


def test_unrelated_parenthesis_still_converted():
    text = "NT$1,134.10 billion (US$35.9 billion)"
    assert annotate_usd(text, NEWS, "zh") == (
        "NT$1,134.10 billion（新台幣 1.1341 兆元） (US$35.9 billion（359 億美元）)")


def test_to_with_bare_larger_first_number():
    assert annotate_usd("from $530 to $2 billion", NEWS, "zh") == "from $530 to $2 billion（20 億美元）"


def test_english_answer_untouched():
    assert annotate_usd("$40.2 billion", NEWS, "en") == "$40.2 billion"


def test_xbrl_usd_values():
    source = "SEC-XBRL:DELL:0001"
    text = ("營業收入：115,844,000,000（USD，期間 A）\n淨利：-2,500,000（USD，期間 A）\n"
            "資產總計：1,003,312,000,000（USD，期間 A）\n基本每股盈餘：1.36（USD/股，期間 A）\n"
            "營業收入：49（TWD，期間 A）")
    assert annotate_usd(text, source, "zh") == (
        "營業收入：1,158.44 億美元（USD，期間 A）\n淨利：-250 萬美元（USD，期間 A）\n"
        "資產總計：1.003312 兆美元（USD，期間 A）\n基本每股盈餘：1.36（USD/股，期間 A）\n"
        "營業收入：49（TWD，期間 A）")
    assert annotate_usd(text, NEWS, "zh") == text
    assert annotate_usd(text, source, "en") == text


def test_generate_prompt_converts_news_without_tw_note(monkeypatch):
    prompts = []

    class _Stub:
        def invoke(self, prompt):
            prompts.append(prompt)
            return AIMessage(content="stub answer")

    monkeypatch.setattr(_cfg, "ADR_PREMIUM", "off")
    monkeypatch.setattr(_g, "_llms", lambda model: {"llm": _Stub()})
    monkeypatch.setattr(_g, "get_market_snapshots", lambda codes, lang: {})
    _g.generate({
        "question": "DELL 營收?", "lang": "zh", "companies": ["DELL"], "peer_company": None,
        "market": "us", "doc_type": None, "news_since_days": None, "answer_shape": None,
        "retrieved": [{"source": NEWS, "content": "Revenue hit $40.2 billion.",
                       "published_at": "2026-11-10"}],
        "history": [],
    })
    assert "$40.2 billion（402 億美元）" in prompts[0]
    assert "標「億元」者已由仟元換算" not in prompts[0]

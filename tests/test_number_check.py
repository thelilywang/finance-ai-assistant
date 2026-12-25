"""回答後核對數字。"""
import time

import pytest
from langchain_core.messages import AIMessage

import src.config as _cfg
import src.graph as _g
from src.i18n import t
from src.number_check import unverified_numbers

PDF = "data/202603_2330_AI1.pdf"
FOXCONN = "data/202603_2317_AI1.pdf"
EDGAR = "EDGAR:AAPL:x"


@pytest.mark.parametrize("answer, name, source, missing", [
    # 瑞昱案例
    ("營收 37.55 億元", PDF, "$ 375.53 億元", ["37.55 億元"]),
    # 四捨五入、捨去、仟元裸數字
    ("14,942.43 億、14,942 億、1.49 兆元、1 兆 4,942 億元", PDF, "1,494,243,284", []),
    ("1,494 億元", PDF, "1,494,243,284", ["1,494 億元"]),
    ("1,494,243,284 元", PDF, "$ 1,494,243,284", ["1,494,243,284 元"]),  # 漏乘 1000
    ("14,943 億", PDF, "1,494,243,284", ["14,943 億"]),
    ("14,900 億元", "https://a", "營收 1.49 兆元", []),
    # 鴻海百萬元表、美股百萬美元、XBRL 完整數值
    ("76.6 億元", FOXCONN, "(百萬元) 外部收入 7,661", []),
    ("$94.9 billion、949 億美元", EDGAR, "Net sales 94,930", []),
    ("$94,930", EDGAR, "Net sales 94,930", ["$94,930"]),
    ("949 億美元", "SEC-XBRL:AAPL:x", "94,930,000,000（USD，", []),
    # EPS 與裸小數
    ("EPS 19.50 元、EPS 9.65", PDF, "每股盈餘 $ 19.50", ["9.65"]),
    # 範圍
    ("2.54 - 3.11 美元", "market", "avg/low/high: 2.8 / 2.54 / 3.11", []),
    ("1,166.7 億 - 1,380.0 億美元", "market", "116.67 billion / 138.00 billion", []),
    ("1,166.7 - 1,390 億美元", "market", "1,166.7 億 / 1,380.0 億", ["1,390 億美元"]),
    ("營收 100 至 120 億元", "https://a", "營收 100 - 120 億元", []),
    # 百分比
    ("下滑 5%、毛利率 66.4％、36 percent", PDF, "-5% 66.41% 營業毛利 100 36", []),
    ("成長 47%", "market", "growth: 0.47", []),
    ("成長 47%", "https://a", "growth: 0.47", ["47%"]),
    ("成長 12%", "https://a", "共 12 億元", ["12%"]),
    # 不抽取
    ("根據[來源1]【來源2】[Source 1]，2026-12-26、115.03.31、2026 Q2、第 3 季、5 家、3 億股、25.3 倍、"
     "3.5x、1.6 奈米、2330、https://a.com/1.5", "x", "", []),
    # 英文
    ("Revenue NT$1,494.2 billion, margin 66.4 percent, $5.2B", PDF, "1,494,243,284 66.4%", ["$5.2B"]),
])
def test_unverified(answer, name, source, missing):
    assert unverified_numbers(answer, [(name, source)]) == missing


def test_skip_fields_and_dedup():
    answer = ("- **已知事實**：營收 5 億元、5 億元\n- **觸發條件**：\n  - 轉積極：毛利率 > 60%\n"
              "- **風險**：下滑 7%\n## 其他\n8%")
    assert unverified_numbers(answer, [], ["觸發條件"]) == ["5 億元", "7%", "8%"]


def test_long_input_fast():
    started = time.monotonic()
    unverified_numbers("1,000 " * 2000 + "9" * 5000 + " " * 5000, [("x", "1,000 " * 2000)])
    assert time.monotonic() - started < 2


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_generate_puts_note_first_after_quarter_note(monkeypatch, lang):
    figures = " ".join(f"{i}.5%" for i in range(10))

    class _Stub:
        def invoke(self, prompt):
            return AIMessage(content=f"營收 375.53 億元、37.55 億元 {figures}")

    monkeypatch.setattr(_cfg, "ADR_PREMIUM", "off")
    monkeypatch.setattr(_g, "_llms", lambda model: {"llm": _Stub()})
    monkeypatch.setattr(_g, "get_market_snapshots", lambda codes, lang: {})
    monkeypatch.setattr(_g, "mixed_unit_sources", lambda sources: set())
    monkeypatch.setattr(_g, "_quarter_note", lambda state, lang: "缺季說明")
    out = _g.generate({
        "question": "2330 營收?", "lang": lang, "companies": ["2330"], "peer_company": None,
        "market": "tw", "doc_type": None, "news_since_days": None, "answer_shape": None,
        "retrieved": [{"source": PDF, "content": "$ 37,553,000", "published_at": "2026-11-10"}],
        "history": [],
    })
    note = out["number_note"]
    assert "37.55 億元" in note and "375.53" not in note  # 仟元來源是 375.53 億
    assert ("等 11 個" if lang == "zh" else "and 3 more") in note
    assert note.startswith(t(lang, "number_unverified", items=""))
    assert out["answer"].startswith(f"缺季說明\n\n{note}\n\n營收")


@pytest.mark.parametrize("answer, expected", [
    ("毛利率 74.8%（866.76/1,158.44）", ["74.8%"]),  # 算式省略單位
    ("年增超過 40%，營收維持 1,500 億元以上", []),  # 概略說法
    ("營收超過 115.84 億美元", ["115.84 億美元"]),  # 位數寫得精確就要核對
])
def test_unitless_formula_and_rough_figures(answer, expected):
    evidence = [("SEC-XBRL:NVDA:1", "營業收入：1,158.44 億美元\n毛利：866.76 億美元")]
    assert unverified_numbers(answer, evidence) == expected

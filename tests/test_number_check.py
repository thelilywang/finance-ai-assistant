"""回答後核對數字。"""
import time
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage

import src.config as _cfg
import src.graph as _g
from src.i18n import t
from src.number_check import fix_swapped, misdated_numbers, unverified_numbers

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
    monkeypatch.setattr(_g, "_period_gaps", lambda state, lang: ("缺季說明", {}))
    out = _g.generate({
        "question": "2330 營收?", "lang": lang, "companies": ["2330"], "peer_company": None,
        "market": "tw", "doc_type": None, "news_since_days": None, "answer_shape": None,
        "retrieved": [{"source": PDF, "content": "$ 37,553,000", "published_at": "2026-11-10"}],
        "history": [],
    })
    note = out["lead_note"]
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


TW_DB = {(2026, 1): None, (2026, 2): None, (2026, 3): None}


@pytest.mark.parametrize("answer, expected", [
    ("2025 Q3 單季營收 9,337.92 億元，2025 上半年累計 24,044.84 億元", ["9,337.92 億元", "24,044.84 億元"]),
    ("2025 年第二季毛利率 35.6%", ["35.6%"]),
    ("營收 9,337.92 億元（2025 Q3）", ["9,337.92 億元"]),
    ("2026 全年營收 24,044.84 億元", ["24,044.84 億元"]),  # 缺 Q4
    ("庫內沒有 2025 全年資料，2026 Q2 單季營收 9,337.92 億元", []),
    ("2026 上半年累計 24,044.84 億元，較 2025 年同期成長 35.6%", []),
    ("2026 Q2 營收 12,000 億元，年增 36%，2025 Q2 為基期", []),
    ("2025 全年營收 3.81 兆元 [來源2]", []),  # 新聞有
    ("最新單季營收 11,000 億元，2025 全年無資料", []),
    ("本益比 25.3 倍，股價 1,500 元", []),
])
def test_misdated_numbers(answer, expected):
    assert misdated_numbers(answer, TW_DB, ["2025 全年營收 3.81 兆元"]) == expected


def test_misdated_numbers_us_calendar_year():
    import datetime as dt
    db = {(2027, 3): dt.date(2026, 10, 25)}
    assert misdated_numbers("2026 Q3 營收 1,158.44 億美元", db, []) == []  # 改寫成日曆年
    assert misdated_numbers("FY2026 Q3 營收 1,158.44 億美元", db, []) == ["1,158.44 億美元"]


def test_misdated_numbers_allows_market_data():
    # 台達電案例：即時市場數據的 EPS 落差涵蓋庫內沒有的期間
    answer = "EPS 低於共識（如 2026 Q4 實際值低於預期 -13.51%）"
    assert misdated_numbers(answer, TW_DB, []) == ["13.51%"]
    assert misdated_numbers(answer, TW_DB, ["2026 Q4：實際 9.03、預期 10.44（-13.51%）"]) == []


def test_misdated_numbers_skips_clause_saying_no_data():
    # 台達電案例：前一分句說沒有該期間，後面分句講的是別的期間
    for answer in ("儘管缺乏 2025 Q2 數據，但近期毛利率維持 34.1%", "There is no data for 2025 Q2, but margin was 34.1%"):
        assert misdated_numbers(answer, TW_DB, []) == []
    assert misdated_numbers("2025 Q2 沒有虧損且毛利率 34.1%", TW_DB, []) == ["34.1%"]
    assert misdated_numbers("2025 Q2 表現穩健，毛利率 34.1%", TW_DB, []) == ["34.1%"]


SWAP_COLUMNS = {
    (2026, 2): [("2026 Q2 單季", {"revenue": Decimal(183_256_000_000), "gross": Decimal(65_000_000_000),
                                "margin": Decimal("35.5"), "eps": Decimal("8.80")}),
                ("2026 1～6 月累計", {"revenue": Decimal(342_609_000_000)})],
    (2026, 3): [("2026 Q3 單季", {"revenue": Decimal(197_059_000_000), "gross": Decimal(67_155_000_000),
                                "margin": Decimal("34.1"), "eps": Decimal("9.04")}),
                ("2026 1～9 月累計", {"revenue": Decimal(539_668_000_000)})]}


@pytest.mark.parametrize("answer, expected", [
    # 台達電案例：毛利率也是 Q3 的，要一起換
    ("- 115 年（2026 年）第 2 季單季營業收入為 1,970.59 億元、毛利率為 34.1% [來源1]。",
     "- 115 年（2026 年）第 2 季單季營業收入為 1,832.56 億元＊、毛利率為 35.5%＊ [來源1]。"),
    ("營收 1,832.56 億元 [來源1]（2026 Q3）", "營收 1,970.59 億元＊ [來源1]（2026 Q3）"),
    # 粗體：註記要在 ** 外面
    ("2026 Q2 單季營收為 **1,970.59 億元**的水準", "2026 Q2 單季營收為 **1,832.56 億元**＊的水準"),
    ("2026 Q2 單季營收為 **1,970.59 億元**。", "2026 Q2 單季營收為 **1,832.56 億元**＊。"),
    ("2026 Q2 營收 1970.6 億元，EPS 9.04 元", "2026 Q2 營收 1,832.6 億元＊，EPS 8.80 元＊"),
    ("2026 Q2 累計營收 5,396.68 億元", "2026 Q2 累計營收 3,426.09 億元＊"),
    # 沒寫年份的季別沿用同句唯一的年份
    ("2026 年上半年累計營收 3,426.09 億元，第 2 季單季營收約 1,970 億元",
     "2026 年上半年累計營收 3,426.09 億元，第 2 季單季營收約 1,833 億元＊"),
    # 另一句寫對的同一個數字不可被動到
    ("2026 Q3 營收 1,970.59 億元。2026 Q2 營收 1,970.59 億元。",
     "2026 Q3 營收 1,970.59 億元。2026 Q2 營收 1,832.56 億元＊。"),
])
def test_fix_swapped_rewrites(answer, expected):
    fixes, left = fix_swapped(answer, dict.fromkeys(SWAP_COLUMNS), SWAP_COLUMNS)
    for old, new in fixes:
        answer = answer.replace(old, new)
    assert (answer, left) == (expected, [])


@pytest.mark.parametrize("answer, left", [
    ("2026 Q2 營收 1,970.59 億元，年增 7.5%", True),  # 增減幅跟著錯的數字，換不了
    ("2026 Q2 營收 1,970.59 億元，創新高", True),
    ("2026 Q2 營收 1,970.59 億元，毛利率 40.2%", True),
    ("2026 Q2 訂單 1,970.59 億元", True),
    ("2025 年營收下滑，2026 年回穩，第 2 季營收 1,970.59 億元", False),  # 兩個年份，不猜是哪一年
    ("2026 Q2 累計營收 1,970.59 億元", True),
    ("2026 Q2 營收 1,970.59 億元（2026 Q3）", True),  # 兩個標籤矛盾，不猜
    ("2026 Q2 營收 1,832.56 億元，2026 Q3 營收 1,970.59 億元", False),
    ("2026 Q3 營收 1,970.59 億元，高於上一季的 1,832.56 億元", False),
    ("營收由 2026 Q2 的 1,832.56 億元增至 1,970.59 億元", False),
    ("2026 上半年累計 3,426.09 億元", False),
    ("2026 Q2 訂單約 2,000 億元", False),
])
def test_fix_swapped_only_reports(answer, left):
    fixes, found = fix_swapped(answer, dict.fromkeys(SWAP_COLUMNS), SWAP_COLUMNS)
    assert fixes == [] and found == ([("1,970.59 億元", "2026 Q3 單季")] if left else [])

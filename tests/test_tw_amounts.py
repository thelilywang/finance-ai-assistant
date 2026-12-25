"""台股申報仟元金額換算與新台幣年增標註。"""
import re

import pytest
from langchain_core.messages import AIMessage

import src.config as _cfg
import src.graph as _g
from src.tw_amounts import annotate, single_quarter_note

PDF = "data/202603_2330_AI1.pdf"
TSMC = """二十、營業收入
(一) 客戶合約收入之細分
產 品 別
115年7月1日
至9月30日
114年7月1日
至9月30日
115年1月1日
至9月30日
114年1月1日
至9月30日
晶　　圓 $ 1,219,768,395 $ 860,962,390 $ 3,261,588,050 $ 2,370,425,365
其　　他  274,474,889  128,955,928  637,138,924  392,538,486
$ 1,494,243,284 $ 989,918,318 $ 3,898,726,974 $ 2,762,963,851 """
ROW = ("4000 營業收入  六(二十)及七  $ 183,256,080   100   $ 124,035,086   100   "
       "$ 342,608,732   100   $ 242,954,492   100")
HEADER = "代碼 項目 附註 115年4月1日至6月30日 114年4月1日至6月30日 115年1月1日至6月30日 114年1月1日至6月30日\n"


def test_revenue_table_converted_with_yoy():
    out = annotate(TSMC, PDF, "zh")
    assert "$ 14,942.43 億元" in out
    assert out.endswith("（新台幣年增：單季 +50.9%、累計 +41.1%）")
    assert "其　　他  274,474,889" in out  # 沒有 $ 的行不動

    en = annotate(TSMC, PDF, "en")
    assert "$ 1,494,243.28 million" in en
    assert en.endswith(" (NT$ YoY: quarter +50.9%, year-to-date +41.1%)")


def test_income_statement_row_with_percent_columns():
    out = annotate(HEADER + ROW, PDF, "zh")
    assert "$ 1,832.56 億元   100" in out and "單季 +47.7%、累計 +41.0%" in out


def test_non_period_header_resets_yoy():
    text = HEADER + "115年9月30日 114年12月31日\n$ 2,000,000 $ 1,000,000 $ 2,000,000 $ 1,000,000"
    out = annotate(text, PDF, "zh")
    assert "20.00 億元" in out and "年增" not in out


def test_left_untouched():
    for text in ("US$ 1,000,000 仟元 $ 2,000,000", "實收資本額 $ 3,000,000,000元"):
        assert annotate(text, PDF, "zh") == text
    assert annotate(TSMC, "https://news.example.com/a", "zh") == TSMC


def test_twse_api():
    text = "營業收入：1,494,243,284\n基本每股盈餘（元）：1,234,567"
    assert annotate(text, "TWSE-API:2330:115Q3", "zh") == (
        "營業收入：14,942.43 億元\n基本每股盈餘（元）：1,234,567")
    assert annotate("$ 500,000 仟元", PDF, "zh") == "$ 5.00 億元"


def test_generate_prompt_gets_converted_amounts_and_note(monkeypatch):
    prompts = []

    class _Stub:
        def invoke(self, prompt):
            prompts.append(prompt)
            return AIMessage(content="stub answer")

    monkeypatch.setattr(_cfg, "ADR_PREMIUM", "off")
    monkeypatch.setattr(_g, "_llms", lambda model: {"llm": _Stub()})
    monkeypatch.setattr(_g, "get_market_snapshots", lambda codes, lang: {})
    monkeypatch.setattr(_g, "mixed_unit_sources", lambda sources: set())
    _g.generate({
        "question": "2330 營收?", "lang": "zh", "companies": ["2330"], "peer_company": None,
        "market": "tw", "doc_type": None, "news_since_days": None, "answer_shape": None,
        "retrieved": [{"source": PDF, "content": TSMC, "published_at": "2026-11-10"}],
        "history": [],
    })
    assert "14,942.43 億元" in prompts[0] and "標「億元」者已由仟元換算" in prompts[0]


def test_rows_mixing_share_counts_untouched():
    # 實際 PDF 的每股盈餘列：第二個數字是股數（仟股），不得換算
    for text in ("本期淨利 $ 505,990,318 25,929,380 $ 19.50",
                 "淨利 3,805,392$  512,863       7.42$", "淨利 8,135,000$  513,000",
                 "本期淨損 23,771)($    802,000      0.03)($"):
        assert annotate(HEADER + text, PDF, "zh") == HEADER + text
    assert "所得稅費用 12.13 億元$" in annotate("所得稅費用 1,212,637$   1,558,864$", PDF, "zh")


def test_share_count_before_dollar_untouched():
    line = "債券基金 無 透過損益按公允價值衡量之金融資產        8,417,000  $       230,962"
    assert annotate(line, "data/202602_2379_AI1.pdf", "zh") == line


def test_mixed_unit_filing_converts_only_tables_marked_thousands():
    src = "data/202603_2317_AI1.pdf"
    lost = "合計 $ 7,661,062 $ 5,496,733"  # 百萬元表，表頭已被切掉
    assert annotate(lost, src, "zh", mixed=True) == lost
    marked = "單位：新台幣仟元\n4000 營業收入 $ 3,015,633,915\n(百萬元) 合併\n外部收入 $ 7,661,062"
    out = annotate(marked, src, "zh", mixed=True)
    assert "$ 30,156.34 億元" in out and "外部收入 $ 7,661,062" in out


def test_generate_reads_prior_quarter_not_retrieved(monkeypatch):
    # 檢索只撈到 Q3 資產負債表時，仍要能算出單季
    q3, q2 = "TWSE-API:2330:115Q3", "TWSE-API:2330:115Q2"
    stored = {q3: "營業收入：3,898,726,974\n營業毛利（毛損）：2,603,984,766",
              q2: "營業收入：2,404,483,690\n營業毛利（毛損）：1,611,606,116"}
    prompts = []

    class _Stub:
        def invoke(self, prompt):
            prompts.append(prompt)
            return AIMessage(content="stub answer")

    monkeypatch.setattr(_cfg, "ADR_PREMIUM", "off")
    monkeypatch.setattr(_g, "_llms", lambda model: {"llm": _Stub()})
    monkeypatch.setattr(_g, "get_market_snapshots", lambda codes, lang: {})
    monkeypatch.setattr(_g, "income_statement_texts", lambda s: {k: stored[k] for k in s})
    _g.generate({
        "question": "revenue?", "lang": "en", "companies": ["2330"], "peer_company": None,
        "market": "tw", "doc_type": None, "news_since_days": None, "answer_shape": None,
        "retrieved": [{"source": q3, "content": "資產總計：1", "published_at": "2026-11-01"}],
        "history": [],
    })
    assert "NT$1,494,243.28 million" in prompts[0] and "66.4%" in prompts[0]


def test_single_quarter_from_cumulative():
    q3, q2 = "TWSE-API:2330:115Q3", "TWSE-API:2330:115Q2"
    texts = {q3: "營業收入：3,898,726,974\n營業毛利（毛損）：2,603,984,766\n營業毛利（毛損）淨額：2,603,984,766",
             q2: "營業收入：2,404,483,690\n營業毛利（毛損）：1,611,606,116"}
    note = single_quarter_note(texts, q3, "zh")
    assert "14,942.43 億元" in note and "9,923.79 億元" in note and "66.4%" in note
    assert single_quarter_note({q3: texts[q3]}, q3, "zh") == ""  # 缺上一季
    assert single_quarter_note(texts, q2, "zh") == ""


GROSS_2 = "GROSS PROFIT  751,295,421  66  493,395,076  59 "


@pytest.mark.parametrize("line, rates", [
    (GROSS_2, "本期 66%、去年同期 59%"),
    ("5950 營業毛利淨額     65,307,950   36    44,048,863   35    124,268,821   36    81,837,285   34  ",
     "單季 36%、去年同季 35%、累計 36%、去年同期累計 34%"),
    ("5950 營業毛利(損)淨額 171,332       21.0       278,116       38.4        436,211       29.0"
     "       502,335       37.6        ", "單季 21.0%、去年同季 38.4%、累計 29.0%、去年同期累計 37.6%"),
    ("Gross profit \u3000 70,307,616 \u3000\u3000 46 \u3000\u3000 73,877,650 \u3000\u3000 49 \u3000\u3000 "
     "139,362,969 \u3000\u3000 46 \u3000\u3000 147,687,142 \u3000\u3000 49 \u3000",
     "單季 46%、去年同季 49%、累計 46%、去年同期累計 49%"),
])
def test_gross_margin_noted(line, rates):
    note = f"（以上為營業毛利，占營收百分比即毛利率：{rates}）"
    assert annotate(line, PDF, "zh", mixed=True) == line.rstrip() + note  # 單位不明：只附毛利率
    out = annotate(line, PDF, "zh")
    assert out.endswith(note)
    # 毛利列沒有 $ 也要換算，否則模型自己把仟元換成億元會差 10 倍
    for amount in re.findall(r"\d{1,3}(?:,\d{3})+", line):
        assert amount not in out and f"{int(amount.replace(',', '')) / 1e5:,.2f} 億元" in out


def test_gross_margin_english_and_with_converted_amounts():
    assert annotate(GROSS_2, PDF, "en") == (
        "GROSS PROFIT  751,295.42 million  66  493,395.08 million  59"
        " (gross profit; % of revenue = gross margin: current period 66%, year-ago period 59%)")
    out = annotate("營業毛利 $ 751,295,421  66  $ 493,395,076  59", PDF, "zh")
    assert "億元" in out and "毛利率" not in out  # 金額帶 $ 不是認得的格式，只換算
    out = annotate("營業毛利 751,295,421  66  493,395,076  59\n合計 $ 2,000,000", PDF, "zh")
    assert "本期 66%" in out and "20.00 億元" in out


@pytest.mark.parametrize("line", [
    "5900 營業毛利(毛損)   (  641,451 ) ( 18 ) (  5,813,721 ) ( 72 )   1,605,226   17  (  4,453,098 ) ( 29 ) ",
    "營業毛利 751,295,421  66",
    "營業毛利 751,295,421  66  493,395,076  59  1,000  10",
    "營業毛利 751,295,421  166  493,395,076  59",
    "營業毛利 751,295,421  -  493,395,076  59",
    "營業毛利率 751,295,421  66  493,395,076  59",
    "GROSS PROFIT RATIO 751,295,421  66  493,395,076  59",
    "本期營業毛利 751,295,421  66  493,395,076  59",
])
def test_gross_margin_not_noted(line):
    assert annotate(line, PDF, "zh") == line


def test_gross_margin_only_for_pdf():
    for source in ("TWSE-API:2330:115Q3", "https://news.example.com/a"):
        assert "毛利率" not in annotate(GROSS_2, source, "zh")


def test_generate_gross_margin_row_has_converted_note(monkeypatch):
    prompts = []

    class _Stub:
        def invoke(self, prompt):
            prompts.append(prompt)
            return AIMessage(content="stub answer")

    monkeypatch.setattr(_cfg, "ADR_PREMIUM", "off")
    monkeypatch.setattr(_g, "_llms", lambda model: {"llm": _Stub()})
    monkeypatch.setattr(_g, "get_market_snapshots", lambda codes, lang: {})
    monkeypatch.setattr(_g, "mixed_unit_sources", lambda sources: set())
    _g.generate({
        "question": "2330 毛利率?", "lang": "zh", "companies": ["2330"], "peer_company": None,
        "market": "tw", "doc_type": None, "news_since_days": None, "answer_shape": None,
        "retrieved": [{"source": PDF, "content": GROSS_2, "published_at": "2026-11-10"}],
        "history": [],
    })
    assert "本期 66%" in prompts[0] and "標「億元」者已由仟元換算" in prompts[0]

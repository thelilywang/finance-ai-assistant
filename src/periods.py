"""期間處理。

指名季度檢索：從問句認出指名的季別、由來源名稱判斷季別，讓檢索能限定在該季來源
（向量相似度分不出季別）。
訂單金額的期間更正：模型偶爾把單季值寫成「過去 12 個月」，prompt 端擋不住，改在生成後修。
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

_QUARTER_NUM = {"一": 1, "二": 2, "三": 3, "四": 4,
                "first": 1, "second": 2, "third": 3, "fourth": 4}
_RELATIVE_YEAR = {"今年": 0, "去年": -1, "前年": -2, "this year": 0, "last year": -1}
# 年度可在季別前（2026 Q2、115 年第 2 季）或後（Q2 2026）；沒有年度時 Q 前面不可黏英數字（2Q26）
_NAMED_QUARTER = re.compile(
    r"(?:(?<!\d)(?P<year>20\d\d|1\d\d|今年|去年|前年)\s*(?:年度?)?\s*的?\s*|(?<![A-Za-z\d]))"
    r"(?:Q(?P<q>[1-4])(?!\d)|第\s*(?P<zh>[1-4一二三四])\s*季"
    r"|(?P<en>first|second|third|fourth)[\s-]+quarter)"
    r"(?:\s*(?:of\s+)?(?P<year_after>20\d\d(?!\d)|this year|last year))?", re.I)


def named_quarters(question: str, company: str) -> list[tuple[int | None, int]]:
    """問句指名的（西元年, 季），沒寫年度為 None；「前三季」「近兩季」「最新一季」不算指名。"""
    found: list[tuple[int | None, int]] = []
    year = None  # 「2026 Q1 和 Q3」後者沿用前一個年度
    for m in _NAMED_QUARTER.finditer(question):
        number = (m["q"] or m["zh"] or m["en"]).lower()
        text = (m["year"] or m["year_after"] or "").lower()
        if text == company:  # 代號 2027、2049 長得像年份
            text = ""
        if text in _RELATIVE_YEAR:
            year = dt.date.today().year + _RELATIVE_YEAR[text]
        elif text:
            year = int(text) + (1911 if len(text) == 3 else 0)  # 3 碼是民國年
        found.append((year, _QUARTER_NUM.get(number) or int(number)))
    return list(dict.fromkeys(found))


def source_quarter(source: str) -> tuple[int, int] | None:
    """由來源名稱判斷（西元年, 季）；認不出回 None。"""
    if m := re.match(r"TWSE-API:\w+:(\d+)Q([1-4])$", source):
        return int(m[1]) + 1911, int(m[2])
    # MOPS 檔名是西元年＋兩位季別（202602 = 2026 Q2），不是月份
    if m := re.search(r"(?:^|/)(20\d\d)0([1-4])_\w+\.pdf$", source):
        return int(m[1]), int(m[2])
    return None


def strip_quarters(question: str, company: str) -> str:
    """去掉季度詞與公司代號（已用來篩選，留著只會干擾相似度）。"""
    text = _NAMED_QUARTER.sub(" ", question)
    text = re.sub(rf"(?<!\d){re.escape(company)}(?!\d)", " ", text)
    return re.sub(r"\s+", " ", text).strip(" ？?") or question


_AMOUNT = r"\$\s*(\d[\d,]*(?:\.\d+)?)\s*billion"
_TTM = r"(?:trailing|last|past)[\s-]+(?:12|twelve)[\s-]+months?"
# 來源句型：季別 … 單季金額 A … TTM 詞 … TTM 金額 B
_SOURCE = re.compile(
    rf"(?:(?:first|second|third|fourth)[\s-]+quarter|\bQ[1-4]\b)[^$]*?{_AMOUNT}"
    rf"[^$]*?{_TTM}[^$,;]*?{_AMOUNT}", re.I)

_ZH_LABEL = (r"(?:(?:過去|最近|近|累計|追蹤|滾動)\s*)?(?<!\d)(?:12|十二)\s*個月"
             r"(?:\s*(?:內|累計|的))*(?:\s*[（(][^（）()\n]*[）)])?")
_EN_LABEL = rf"(?:\b(?:over|in)\s+the\s+|\bthe\s+)?\b{_TTM}"
# 標籤與金額之間：同一子句，且不能隔著別的金額
_GAP = r"(?:(?!億|billion|\.\s)[^，。；,;\n])*?"


def fix_periods(answer: str, contents: list[str]) -> str:
    """答案中「TTM 標籤 + 單季金額」改成單季標籤；只改標籤，不改數字。"""
    quarter: set[Decimal] = set()
    ttm: set[Decimal] = set()
    for content in contents:
        for sentence in re.split(r"(?<=[.!?])\s+", content):
            for m in _SOURCE.finditer(sentence):
                a, b = (Decimal(x.replace(",", "")) for x in m.groups())
                quarter.add(a)
                ttm.add(b)
    # ponytail: 只處理 billion／億，且標籤須在金額之前；其他單位或語序出現時再擴充
    for value in quarter - ttm:
        yi = f"{(value * 10).normalize():,f}".replace(",", ",?").replace(".", r"\.")
        en = f"{value:,f}".replace(",", ",?").replace(".", r"\.")
        answer = re.sub(rf"{_ZH_LABEL}(?={_GAP}(?<![\d,.]){yi}\s*億)", "單季", answer)
        answer = re.sub(rf"{_EN_LABEL}(?={_GAP}\$\s*{en}\s*billion)", "single-quarter",
                        answer, flags=re.I)
    return answer

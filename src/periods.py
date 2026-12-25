"""訂單金額的期間更正：模型偶爾把單季值寫成「過去 12 個月」，prompt 端擋不住，改在生成後修。"""
from __future__ import annotations

import re
from decimal import Decimal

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

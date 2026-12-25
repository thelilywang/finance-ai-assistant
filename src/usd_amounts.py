"""組 prompt 時在英文金額後面標上中文單位換算（$40.2 billion → 402 億美元）。

模型自行把 billion／million 換成億常差 10 倍，先算好給它照抄。只做字串與 Decimal 運算，不四捨五入。
"""
from __future__ import annotations

import re
from decimal import Decimal

_EXPONENT = {"t": 12, "trillion": 12, "b": 9, "bn": 9, "billion": 9,
             "m": 6, "mn": 6, "million": 6}
_NUMBER = r"\d[\d,]*(?:\.\d+)?"
# 前綴整串抓進來再判斷幣別：只擋開頭的話，「HK$5-$6 billion」的後半會被當成美元
_PREFIX = r"(?:(?:US|NT|HK) |[A-Za-z]*)\$"
_AMOUNT = re.compile(
    rf"(?<![A-Za-z])(?P<prefix>{_PREFIX})\s?(?P<low>{_NUMBER})"
    rf"(?:\s?(?P<sep>-|–|—|to)\s?(?P<prefix2>{_PREFIX})?\s?(?P<high>{_NUMBER}))?"
    r"(?:[\s-]?(?P<unit>trillion|billion|million)|\s?(?P<abbr>bn|mn)|(?P<letter>[tbm])(?![-&]))"
    r"(?![A-Za-z])"
    r"(?!\s*[（(][^（）()\n]*[兆億萬]\s*(?:美元|元))",  # 後面已有括號換算就不重複標
    re.I)
_CURRENCY = {"": "美元", "US": "美元", "NT": "新台幣", "T": "新台幣"}
# SEC-XBRL 結構化數字是「元」的完整數值；只認 USD，USD/股（每股盈餘）不動
_XBRL_USD = re.compile(rf"(?<![\d,.])(-?{_NUMBER})(?=（USD，)")


def _to_zh_unit(values: list[Decimal]) -> str:
    """同一組金額用同一個單位（依絕對值最大者）。"""
    top = max(abs(v) for v in values)
    exponent, unit = (12, "兆") if top >= 10**12 else (8, "億") if top >= 10**8 else (4, "萬")
    scale = Decimal(10) ** exponent
    return " 至 ".join(f"{(v / scale).normalize():,f}" for v in values) + " " + unit


def _annotate_match(m: re.Match) -> str:
    low, high = (Decimal(g.replace(",", "")) if g else None for g in (m["low"], m["high"]))
    values, prefix = [low] if high is None else [low, high], m["prefix"]
    # 「$530 to $2 billion」的 530 是另一個單位的數字（股價等），只換算後者
    if high is not None and m["sep"].lower() == "to" and low > high:
        values, prefix = [high], m["prefix2"] or prefix
    currency = _CURRENCY.get(prefix.rstrip("$ ").upper())
    if currency is None:  # HK$、CA$ 等其他幣別不標
        return m[0]
    scale = Decimal(10) ** _EXPONENT[(m["unit"] or m["abbr"] or m["letter"]).lower()]
    amount = _to_zh_unit([v * scale for v in values])
    text = f"新台幣 {amount}元" if currency == "新台幣" else f"{amount}美元"
    return f"{m[0]}（{text}）"


def annotate_usd(content: str, source: str, lang: str) -> str:
    """回傳標好中文單位換算的來源文字；英文回答原樣回傳。"""
    if lang == "en":
        return content
    content = _AMOUNT.sub(_annotate_match, content)
    if source.startswith("SEC-XBRL:"):
        content = _XBRL_USD.sub(
            lambda m: f"{_to_zh_unit([Decimal(m[1].replace(',', ''))])}美元", content)
    return content

"""回答後核對數字：回答裡的金額、EPS、百分比由程式比對參考資料。

找不到依據的數字只回報；標錯季別的，整段都能換成該季正確值才更正。原則：寧可漏標、不可亂標。
"""
from __future__ import annotations

import re
from collections.abc import Collection
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import NamedTuple

from .periods import misdated_segments, quarter_segments
from .tw_amounts import is_tw_pdf

_NOISE = re.compile(
    r"https?://[A-Za-z0-9\-._~:/?#@!$&'*+,;=%]+|[\[【]\s*(?:來源|Source)[^\[\]【】\n]*[\]】]", re.I)
_NUMBER = re.compile(
    r"(?<![A-Za-z0-9_.,])(?<![A-Za-z]-)"
    r"(?P<prefix>(?:(?:US|NT|HK)?\$|(?:USD|NTD|TWD)(?![A-Za-z]))\s?[-+−]?\s?)?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?!\d)(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s?(?P<unit>兆|[十百千仟]?\s?億|[百千仟]?\s?萬|[千仟]"
    r"|(?i:trillion|billion|million|thousand|bn|mn)(?![A-Za-z])|[TBM](?![A-Za-z&\-])))?"
    r"(?P<cur>\s?(?:美元|美金|新台幣|台幣|元(?![大旦年月素件])|(?:USD|NTD|TWD)(?![A-Za-z])))?"
    r"(?P<pct>\s?(?:%|％|(?:percent|pct)(?![A-Za-z])))?")
_SCALE = {"兆": 12, "億": 8, "萬": 4, "千": 3, "仟": 3, "trillion": 12, "t": 12, "billion": 9,
          "bn": 9, "b": 9, "million": 6, "mn": 6, "m": 6, "thousand": 3}
_LEAD = {"十": 1, "百": 2, "千": 3, "仟": 3}
_RANGE = re.compile(r"\s*(?:-|–|—|~|～|至|到|to)\s*")
# 後面接這些代表是倍數、非金額量詞、日期或型號
_NOT_AMOUNT = re.compile(
    r"\s*(?:倍|[xX×](?![A-Za-z])|股|張|家|人|檔|個|次|天|日|[年月季](?![增減])|週|周|點|項|筆|座"
    r"|台(?!幣)|片|顆|奈米|吋|代|歲|(?:shares?|times)(?![A-Za-z]))|[A-Za-z]|\.\d|/\d")


# 「超過 40%」「1,500 億元以上」是概略說法，不是引用
_OVER = re.compile(r"(?:超過|逾|突破|高於|低於|不到|(?i:over|above|below|under|(?:more|less) than))\s*$")
_OR_MORE = re.compile(r"\s*(?:以上|以下|(?i:or (?:more|less)))")


# 增減幅是跨期比較，不屬於單一期間
_GROWTH = re.compile(
    r"(?:增|減|成長|衰退|上升|下滑|下降|(?i:grew|growth|up|down|increase[ds]?|decrease[ds]?|rose|fell))"
    r"[^\d，,、。]{0,8}[+\-−]?\d+(?:\.\d+)?\s?[%％]")


class _Num(NamedTuple):
    text: str
    start: int
    end: int
    digits: str
    scale: Decimal | None  # 自帶單位的倍率；裸數字為 None
    currency: bool
    percent: bool


def _scale(unit: str) -> Decimal:
    unit = unit.replace(" ", "").lower()
    lead = _LEAD.get(unit[0], 0) if len(unit) == 2 and unit[1] in "億萬" else 0
    return Decimal(10) ** (lead + _SCALE[unit[1] if lead else unit])


def _parse(text: str) -> list[_Num]:
    nums = []
    for m in _NUMBER.finditer(text):
        scale = _scale(m["unit"]) if m["unit"] else Decimal(1) if m["cur"] and "元" in m["cur"] else None
        nums.append(_Num(m[0].strip(), m.start(), m.end(), m["num"], scale,
                         bool(m["prefix"] or m["cur"]), bool(m["pct"])))
    # 範圍「2.54 - 3.11 億」：前者沒寫單位時沿用後者的
    for i in range(len(nums) - 2, -1, -1):
        a, b = nums[i], nums[i + 1]
        if (a.scale is None and not a.percent and _RANGE.fullmatch(text, a.end, b.start)
                and _value(a.digits) <= _value(b.digits)):
            nums[i] = a._replace(scale=b.scale, currency=a.currency or b.currency, percent=b.percent)
    return nums


def _value(digits: str) -> Decimal:
    return Decimal(digits.replace(",", ""))


def _is_rough(answer: str, start: int, end: int, digits: str) -> bool:
    """只有兩位以內有效數字才算概略；「超過 37.55 億」照樣核對。"""
    return (len(digits.replace(",", "").replace(".", "").strip("0")) <= 2
            and bool(_OVER.search(answer[max(0, start - 12):start]) or _OR_MORE.match(answer, end)))


def _claims(answer: str) -> list[tuple[str, Decimal, Decimal, str]]:
    """回答裡要核對的數字：(原文, 完整數值, 最後一位的單位, 類別 percent／amount／bare)。"""
    nums = _parse(answer)
    claims, dropped, i = [], set(), len(nums) - 1
    while i >= 0:
        n = nums[i]
        after_range = i + 1 in dropped and _RANGE.fullmatch(answer, n.end, nums[i + 1].start)
        if after_range or (not n.percent and not answer[n.start:n.end].endswith(("元", "幣", "金", "D"))
                           and _NOT_AMOUNT.match(answer, n.end)):
            dropped.add(i)
        i -= 1
    i = 0
    while i < len(nums):
        n = nums[i]
        keep = i not in dropped and (n.percent or n.currency or n.scale is not None or "." in n.digits)
        scale = n.scale or Decimal(1)
        value = _value(n.digits) * scale
        step = scale.scaleb(-len(n.digits.partition(".")[2]))
        start, end = n.start, n.end
        # 「1 兆 4,942 億」是同一個數
        while (i + 1 < len(nums) and i + 1 not in dropped and n.scale and n.scale >= 10**8
               and (nxt := nums[i + 1]).scale and nxt.scale < n.scale
               and not answer[end:nxt.start].strip()):
            n, i, end = nxt, i + 1, nxt.end
            value += _value(n.digits) * n.scale
            step = n.scale.scaleb(-len(n.digits.partition(".")[2]))
        if keep and not _is_rough(answer, start, end, nums[i].digits):
            bare = n.scale is None and not n.currency
            claims.append((answer[start:end].strip(), value, step,
                           "percent" if n.percent else "bare" if bare else "amount"))
        i += 1
    return claims


def _evidence_values(name: str, text: str) -> tuple[set[Decimal], set[Decimal], set[Decimal]]:
    """單一來源可當依據的 (金額類數值, 百分比類數值, 不計單位的字面數值)。"""
    tw = name.startswith("TWSE-API:") or is_tw_pdf(name)
    edgar = name.startswith("EDGAR:")
    factors = [10**3] if tw else [10**3, 10**6] if edgar else []
    if tw and "百萬元" in text:
        factors.append(10**6)
    amounts, percents, literals = set(), set(), set()
    for n in _parse(_NOISE.sub(" ", text)):
        value, decimal = _value(n.digits), "." in n.digits
        literals.add(value)
        if n.percent:
            percents.add(value)
            continue
        if n.scale is not None:
            amounts.add(value * n.scale)
            continue
        # 千分位整數在申報表格裡是仟元／百萬元，不可當原值，否則差 1000 倍會漏掉
        if decimal or "," not in n.digits or not factors:
            amounts.add(value)
        amounts.update(value * f for f in factors)
        if not n.currency and (decimal or tw or edgar):
            percents.add(value)
            if decimal and name == "market":
                percents.add(value * 100)
    return amounts, percents, literals


def _found(value: Decimal, step: Decimal, sources: set[Decimal]) -> bool:
    """來源數值四捨五入或無條件捨去到回答所寫的位數後相等。"""
    low, high = value - step, value + step
    return any(low <= s <= high and any((s / step).to_integral_value(r) * step == value
                                        for r in (ROUND_HALF_UP, ROUND_FLOOR))
               for s in sources)


def _drop_fields(answer: str, skip_fields: Collection[str]) -> str:
    lines, skipping = [], False
    for line in answer.split("\n"):
        if m := re.match(r"- \*\*(.+?)\*\*", line):
            skipping = m[1].rstrip("：:") in skip_fields
        elif line.startswith("#"):
            skipping = False
        lines.append(" " * len(line) if skipping else line)  # 留空白，其餘文字的位置不變
    return "\n".join(lines)


def misdated_numbers(answer: str, available: dict, others: list[str],
                     skip_fields: Collection[str] = ()) -> list[str]:
    """回答中標成「庫內沒有的期間」的金額與比率；增減幅不算。

    others 是財報以外的依據（新聞、即時市場數據），本來就會寫到庫內沒有的期間，裡面有的數字不算。
    """
    amounts, percents = set(), set()
    for text in others:
        a, p, _ = _evidence_values("news", text)
        amounts |= a
        percents |= p
    text = _NOISE.sub(" ", _drop_fields(answer, skip_fields))
    return list(dict.fromkeys(
        raw for segment in misdated_segments(text, available)
        for raw, value, step, kind in _claims(_GROWTH.sub(" ", segment))
        if kind != "bare" and not _found(value, step, percents if kind == "percent" else amounts)))


def fix_swapped(answer: str, available: dict, columns: dict[tuple[int, int], list[tuple[str, dict]]],
                skip_fields: Collection[str] = (), rewrite: bool = True,
                ) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """庫內兩季互相標錯的營收、毛利金額：([(原句片段, 更正後)], [(改不了的數字, 正確欄名)])。

    columns 是 {(年, 季): 關鍵數字表的欄位}。同一段已有該季自己的數字時不算錯：
    「Q2 的 A 增至 B」「Q3 為 A，上一季為 B」都是正確寫法。rewrite=False 時一律只提醒。
    """
    def matches(value: Decimal, step: Decimal, key: tuple[int, int]) -> list[tuple[str, dict, int]]:
        return [(header, row, i) for i, (header, row) in enumerate(columns[key])
                if _found(value, step, {row[r] for r in ("revenue", "gross") if r in row})]

    text = _NOISE.sub(lambda m: " " * len(m[0]), _drop_fields(answer, skip_fields))
    segments = quarter_segments(text, available)
    fixes, left = {}, {}
    for s in segments:
        claims = _claims(s.text)
        # 該季沒有單季值時，模型會拿年初至今的累計值當單季
        if len(cells := columns.get(s.period, [])) == 2 and not _CUMULATIVE.search(s.text):
            (_, single), (ytd_header, ytd) = cells
            missing = {"percent": ("margin",), "amount": ("revenue", "gross")}
            left.update((raw, ytd_header) for raw, value, step, kind in claims for r in missing.get(kind, ())
                        if r in ytd and r not in single and _ROW_NAMES[r].search(s.text)
                        and _found(value, step, {ytd[r]}))
        # 兩位有效數字以內太粗略，會碰巧相符
        amounts = [c for c in claims if c[3] == "amount" and c[1] >= c[2] * 100]
        if s.period not in columns or any(matches(v, step, s.period) for _, v, step, _ in amounts):
            continue
        wrong = []
        for raw, value, step, _ in amounts:
            hits = [h for key in columns for h in matches(value, step, key)]
            if len(hits) == 1:
                wrong.append((raw, *hits[0]))
        if not wrong:
            continue
        old = answer[s.start:s.end]
        overlaps = any(o is not s and o.start < s.end and s.start < o.end for o in segments)
        new = None if overlaps or not rewrite else _swap_column(old, s, claims, wrong, columns[s.period])
        if new:
            fixes[old] = new
        else:
            left.update((raw, header) for raw, header, _, _ in wrong)
    return list(fixes.items()), list(left.items())


FIX_MARK = "＊"  # 全形：半形 * 成對時會被 Markdown 當成斜體

# 比較、趨勢用語是照錯的數字寫的，換了數字句子也不會對
_TREND = re.compile(
    r"[較比增減升降漲跌優]|成長|衰退|新[高低]|[高低]於|超過|不到|突破"
    r"|\b(?:gr[eo]w\w*|up|down|increas\w*|decreas\w*|declin\w*|rose|fell|higher|lower|record|than|compared|versus|vs)\b",
    re.I)
_CUMULATIVE = re.compile(r"累計|累積|上半年|前[二三2-3]季|月|cumulative|year[- ]to[- ]date|YTD|months|first half", re.I)
_ROW_NAMES = {"revenue": re.compile(r"營收|營業收入|revenue|sales", re.I),
              "gross": re.compile(r"毛利(?!率)|gross profit", re.I),
              "margin": re.compile(r"毛利率|gross margin", re.I),
              "eps": re.compile(r"每股盈餘|EPS|earnings per share", re.I)}


def _swap_column(old: str, segment, claims: list, wrong: list, target: list[tuple[str, dict]]) -> str | None:
    """整段數字從標錯的那一欄換成該季同類欄位的值；有任何一個換不了就回 None，不改一半。"""
    source, index = wrong[0][2:]
    if (any(w[2] is not source for w in wrong) or index >= len(target) or _TREND.search(segment.sentence)
            or bool(_CUMULATIVE.search(segment.text)) != (index == 1)):
        return None
    right = target[index][1]
    for raw, value, step, kind in claims:
        rows = [r for r in (("margin",) if kind == "percent" else ("revenue", "gross", "eps"))
                if r in source and _found(value, step, {source[r]}) and _ROW_NAMES[r].search(segment.text)]
        nums = _parse(raw)
        if len(rows) != 1 or right.get(rows[0], -1) < 0 or len(nums) != 1 or old.count(raw) != 1:
            return None
        digits = nums[0].digits
        places = Decimal(1).scaleb(-len(digits.partition(".")[2]))
        new = (right[rows[0]] / (nums[0].scale or 1)).quantize(places, ROUND_HALF_UP)
        if not new:
            return None
        fixed = raw.replace(digits, f"{new:,f}")
        if new == Decimal(digits.replace(",", "")):
            old = old.replace(raw, fixed)
        else:
            # 標在粗體結尾之後：夾在 ** 裡面時，後面接中文字會讓粗體失效
            old = re.sub(re.escape(raw) + r"(\**)", lambda m, f=fixed: f"{f}{m[1]}{FIX_MARK}", old)
    return old


_PER_SHARE = re.compile(r"(?:per share|\bEPS\b)[^A-Za-z]{0,120}", re.I)
_USD_EPS = re.compile(r"(?:US\$\s?(?P<a>\d+\.\d\d)(?!\d)|(?<![\d.,])(?P<b>\d+\.\d\d)\s*美元)")


def fix_adr_eps(answer: str, filings: list[str], others: list[str], lang: str) -> list[tuple[str, str]]:
    """ADR 申報的每股盈餘（新台幣、每普通股）被寫成美元時改回正確幣別：[(原文, 更正後)]。

    只認申報「per share／EPS」後面的數字，且股價、新聞等其他來源沒有同一個數字。
    """
    filed = {n for text in filings for m in _PER_SHARE.finditer(text) for n in re.findall(r"\d+\.\d\d(?!\d)", m[0])}
    elsewhere = {n for text in others for n in re.findall(r"(?<![\d.])\d+\.\d\d(?!\d)", text)}
    fixes = {}
    for m in _USD_EPS.finditer(answer):
        value = m["a"] or m["b"]
        if value in filed - elsewhere:
            fixes[m[0]] = (f"NT${value} per common share{FIX_MARK}" if lang == "en"
                           else f"新台幣 {value} 元（每普通股）{FIX_MARK}")
    return list(fixes.items())


def unverified_numbers(answer: str, evidence: list[tuple[str, str]],
                       skip_fields: Collection[str] = ()) -> list[str]:
    """回傳 answer 中找不到依據的數字原文（去重、依出現順序）。"""
    claims = _claims(_NOISE.sub(" ", _drop_fields(answer, skip_fields)))
    if not claims:
        return []
    found: dict[str, set[Decimal]] = {"amount": set(), "percent": set(), "bare": set()}
    for name, text in evidence:
        amounts, percents, literals = _evidence_values(name, text)
        found["amount"] |= amounts
        found["percent"] |= percents
        # 算式裡常省略單位（866.76/1,158.44），字面相同就算找到
        found["bare"] |= amounts | literals
    return list(dict.fromkeys(
        text for text, value, step, kind in claims
        if not _found(value, step, found[kind])))

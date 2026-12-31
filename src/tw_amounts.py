"""台股申報（MOPS PDF／TWSE-API）金額單位是仟元，切段後單位常遺失，模型會差 1000 倍。

只在組 prompt 時換算並附上新台幣年增率，不改 DB、不動 ingest。原則：沒把握就不標。
"""
from __future__ import annotations

import re

_PDF_SOURCE = re.compile(r"(^|/)\d{6}_\w+_AI\w+\.pdf$")
_AMOUNT = r"(?<![\d,.])\d{1,3}(?:,\d{3})+(?!\d|[.,]\d)"
_AMOUNT_RE = re.compile(_AMOUNT)
# 後綴：元／股／萬等代表本來就不是仟元，不換算；仟元／千元連後綴一起換掉
_CONVERT_RE = re.compile(rf"({_AMOUNT})(?!\s*(?:元|股|百萬|萬|億))(?:\s*(?:仟元|千元))?")
_DOLLAR_RE = re.compile(rf"\$[\s(（]*{_AMOUNT}")
_SKIP_PDF_RE = re.compile(
    r"US\$|美金|美元|日圓|日幣|歐元|人民幣|港幣|港元|股數|仟股"
    r"|(?<![A-Za-z])(?:USD|JPY|EUR|CNY|RMB|HKD|GBP|KRW|SGD|CHF|CAD|AUD|THB|MYR|VND|INR)(?![A-Za-z])"
)
_MILLION_RE = re.compile(r"百\s*萬\s*元")
_THOUSAND_RE = re.compile(r"單\s*位\s*[:：]\s*(?:新\s*台\s*幣\s*)?[仟千]\s*元")
# $ 旁有小數（每股盈餘列）：同列常混股數（仟股），整行不碰
_EPS_RE = re.compile(r"\$\s*\d{1,3}\.\d{2}(?![\d%])|(?<![\d,.])\d{1,3}\.\d{2}(?:\)\()?\$")
# 有些 PDF 抽出來 $ 黏在數字後面；這種行裡沒帶 $ 的數字多半是股數
_TRAILING_RE = re.compile(r"\d(?:\)\()?\$")
_BARE_RE = re.compile(rf"{_AMOUNT}(?!(?:\)\()?\$)")
# 括號或負號的金額不算年增率
_SIGNED_RE = re.compile(rf"[(（\-−][\s$]*{_AMOUNT}|{_AMOUNT}\s*[)）]")
# 第一個分支是期間欄（會被辨識）；其餘日期寫法只用來讓前面的表頭失效
_DATE_RE = re.compile(
    r"(\d{3})\s*年\s*(\d{1,2})\s*月\s*1\s*日\s*至\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
    r"|\d{3}\s*年\s*(?:\d{1,2}\s*月\s*\d{1,2}\s*日|度|第)"
    r"|\d{3}[./]\d{1,2}[./]\d{1,2}"
)
# 整行只能是「毛利科目 + 2 或 4 組（金額 百分比）」；切段後看不到「%」欄名，模型會認不得毛利率
_GROSS_RE = re.compile(
    r"\s*(?:\d{4}\s+)?(?:營業毛利(?:\s*[（(](?:毛損|損)[）)])?(?:淨額)?|(?i:gross profit(?:\s*\(loss\))?))"
    r"(?P<cells>(?:(?:\s+\d{1,3}(?:,\d{3})+\s+(?:100(?:\.0+)?|\d{1,2}(?:\.\d+)?)){2}){1,2})\s*"
)
_GROSS_LABELS = {
    "zh": {2: ("本期", "去年同期"), 4: ("單季", "去年同季", "累計", "去年同期累計")},
    "en": {2: ("current period", "year-ago period"),
           4: ("quarter", "year-ago quarter", "year-to-date", "year-ago year-to-date")},
}


def _gross_margin(line: str, lang: str) -> str:
    m = _GROSS_RE.fullmatch(line)
    if not m:
        return ""
    rates = m["cells"].split()[1::2]
    labels = _GROSS_LABELS["en" if lang == "en" else "zh"][len(rates)]
    pairs = [f"{label} {rate}%" for label, rate in zip(labels, rates, strict=True)]
    if lang == "en":
        return f" (gross profit; % of revenue = gross margin: {', '.join(pairs)})"
    return f"（以上為營業毛利，占營收百分比即毛利率：{'、'.join(pairs)}）"


def _columns(run: list[re.Match]) -> int:
    """一串相鄰日期是否為可比較的期間表頭：回傳欄數 4、2 或 0（不認得）。"""
    if len(run) not in (2, 4) or any(m[1] is None for m in run):
        return 0
    p = [tuple(map(int, m.groups())) for m in run]  # (年, 起月, 迄月, 迄日)
    pairs_ok = all(a[0] - 1 == b[0] and a[1:] == b[1:] for a, b in zip(p[::2], p[1::2], strict=True))
    if len(p) == 2:
        return 2 if pairs_ok else 0
    q, ytd = p[0], p[2]
    return 4 if pairs_ok and q[0] == ytd[0] and q[1] != 1 and ytd[1] == 1 and q[2] == ytd[2] else 0


def _headers(content: str) -> list[tuple[int, int]]:
    """回傳 [(表頭結束位置, 欄數)]，依出現順序。"""
    runs: list[list[re.Match]] = []
    for m in _DATE_RE.finditer(content):
        if runs and not content[runs[-1][-1].end():m.start()].strip():
            runs[-1].append(m)
        else:
            runs.append([m])
    return [(run[-1].end(), _columns(run)) for run in runs]


def _yoy(line: str, columns: int, lang: str) -> str:
    values = [int(a.replace(",", "")) for a in _AMOUNT_RE.findall(line)]
    if len(values) != columns or _SIGNED_RE.search(line) or 0 in values[1::2]:
        return ""
    rates = [f"{(cur / prior - 1) * 100:+.1f}%" for cur, prior in zip(values[::2], values[1::2], strict=True)]
    if lang == "en":
        body = f"quarter {rates[0]}, year-to-date {rates[1]}" if columns == 4 else rates[0]
        return f" (NT$ YoY{':' if columns == 4 else ''} {body})"
    body = f"：單季 {rates[0]}、累計 {rates[1]}" if columns == 4 else f" {rates[0]}"
    return f"（新台幣年增{body}）"


def _skip_pdf(line: str) -> bool:
    dollar, bare = _DOLLAR_RE.search(line), _BARE_RE.search(line)
    return bool(not dollar or _SKIP_PDF_RE.search(line) or _EPS_RE.search(line)
                # 第一個 $ 之前就有裸數字：附表的「股數 $ 帳面金額」列
                or (bare and (bare.start() < dollar.start() or _TRAILING_RE.search(line))))


def is_tw_pdf(source: str) -> bool:
    return bool(_PDF_SOURCE.search(source))


def annotate(content: str, source: str, lang: str, mixed: bool = False,
             margin: bool = True) -> str:
    """台股申報內文的仟元金額換算成億元（en：million），PDF 期間表另附年增率、毛利列另附毛利率；
    其他來源原樣回傳。margin=False 不附毛利率，供呼叫端判斷金額是否真的換算過。

    mixed：整份申報另有「百萬元」表格（鴻海）。切段後表頭會遺失，此時只換算本段內
    標明仟元的表；年增率與單位無關，照標。
    """
    api = source.startswith("TWSE-API:")
    if not (api or _PDF_SOURCE.search(source)):
        return content

    def convert(m: re.Match) -> str:
        value = int(m[1].replace(",", ""))
        if value < 100_000:
            return m[0]
        return f"{value / 1e3:,.2f} million" if lang == "en" else f"{value / 1e5:,.2f} 億元"

    headers = [] if api else _headers(content)
    out, pos, thousands = [], 0, not mixed
    for line in content.split("\n"):
        if _MILLION_RE.search(line):
            thousands = False
        elif _THOUSAND_RE.search(line):
            thousands = True
        skip = ("單位：股" in line or "每股" in line) if api else (
            # 毛利列沒有 $，但格式已整行確認過，照樣換算
            _skip_pdf(line) and not _GROSS_RE.fullmatch(line))
        if not skip:
            # ponytail: 沿用最近的期間表頭；其後若有無日期欄名的同欄數表格會誤套，需版面解析才能根治
            columns = next((n for end, n in reversed(headers) if end <= pos), 0)
            note = _yoy(line, columns, lang) if columns else ""
            new = _CONVERT_RE.sub(convert, line) if thousands else line
            new = new.rstrip() + note if note else new
        else:
            new = line
        # 百分比與單位無關，略過換算的行與 mixed 申報也照標
        if margin and not api and (gross := _gross_margin(line, lang)):
            new = new.rstrip() + gross
        out.append(new)
        pos += len(line) + 1
    return "\n".join(out)


# ADR 申報（TSM）表格抽成一整行；US$ 開頭的是美元
_ADR_AMOUNT_RE = re.compile(
    r"(?<!US)(?P<dollar>\$\s*)?(?<!US\$)(?<!US\$ )(?<![\d,.])(?P<n>\d{1,3}(?:,\d{3}){2,})(?![\d,.]|\s*(?:元|shares))")
_ADR_UNIT_RE = re.compile(r"in\s+thousands\s+of\s+new\s+taiwan\s+dollars", re.I)


def annotate_adr(content: str, lang: str) -> str:
    """ADR 發行公司申報的新台幣仟元金額換算成億元（en：million）；呼叫端先確認該份申報以仟元計。

    $ 一併換成「新台幣」：留著「$ 12,703.80 億元」模型會讀成美元。
    """
    def convert(m: re.Match) -> str:
        # 「…shares outstanding… (in thousands) 25,930,512」是股數；兩者之間有 $ 就是金額
        before = content[max(0, m.start() - 250):m.start()]
        if not m["dollar"] and re.search(r"\bshares\b[^$]*$", before, re.I):
            return m[0]
        value = int(m["n"].replace(",", ""))
        return f"NT${value / 1e3:,.2f} million" if lang == "en" else f"新台幣 {value / 1e5:,.2f} 億元"

    unit = "in New Taiwan Dollars, converted to millions" if lang == "en" else "金額為新台幣，已換算成億元"
    return _ADR_AMOUNT_RE.sub(convert, _ADR_UNIT_RE.sub(unit, content))


def quarter_pair(source: str) -> list[str]:
    """算單季所需的 [本季, 上一季] 來源；不是第 2～4 季的 TWSE-API 來源回空 list。"""
    m = re.fullmatch(r"(TWSE-API:\w+:\d+Q)([2-4])", source)
    return [source, f"{m[1]}{int(m[2]) - 1}"] if m else []


def single_quarter_note(texts: dict[str, str], source: str, lang: str) -> str:
    """TWSE 損益表是累計數：本季與上一季都有入庫時，算好單季營收與毛利率，不讓模型自己相減。

    texts 是 {來源: 原始內文}；缺任一季或任一欄位就回空字串。
    """
    pair = quarter_pair(source)
    if not pair:
        return ""
    q = source[-1]
    values = []
    for text in (texts.get(s, "") for s in pair):
        for name in ("營業收入", r"營業毛利（毛損）"):
            found = re.search(rf"^{name}：(-?[\d,]+)$", text, re.M)
            if not found:
                return ""
            values.append(int(found[1].replace(",", "")))
    revenue, gross = values[0] - values[2], values[1] - values[3]
    if revenue <= 0:
        return ""
    margin = gross / revenue * 100
    if lang == "en":
        return (f"(Q{q} single quarter, computed from the cumulative figures: revenue NT${revenue / 1e3:,.2f} million, "
                f"gross profit NT${gross / 1e3:,.2f} million, gross margin {margin:.1f}%)")
    return (f"（第 {q} 季單季，已由累計數算出，直接引用：營業收入 {revenue / 1e5:,.2f} 億元、"
            f"營業毛利 {gross / 1e5:,.2f} 億元、毛利率 {margin:.1f}%）")

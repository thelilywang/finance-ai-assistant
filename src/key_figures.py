"""關鍵數字表：營收、毛利、毛利率、EPS 由程式直接取自結構化資料，不經過 LLM。

純函式，不連 DB。原則：沒把握就不列，絕不猜。
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import ROUND_HALF_UP, Decimal

from .i18n import t
from .tw_amounts import _AMOUNT_RE, _SIGNED_RE

_EPS_RE = re.compile(r"(?<![\d,.])\d+\.\d{2}(?![\d.%])")
_SIGNED_EPS_RE = re.compile(r"[(（\-−][\s$]*\d+\.\d{2}|\d+\.\d{2}\s*[)）]")
_XBRL = r"^{name}：(-?[\d,]+(?:\.\d+)?)（{unit}，期間 (\d{{4}}-\d\d-\d\d)~(\d{{4}}-\d\d-\d\d)）"
_ROWS = ("revenue", "gross", "margin", "eps")


def _number(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _only(values: set):
    """候選完全一致才採用。"""
    return next(iter(values)) if len(values) == 1 else None


def _api(text: str, label: str) -> Decimal | None:
    return _only({_number(v) for v in re.findall(rf"^{label}：(-?[\d,]+(?:\.\d+)?)$", text, re.M)})


def _pdf_quarter(pdfs: list[str], cumulative: Decimal, amount: re.Pattern, signed: re.Pattern) -> set[Decimal]:
    """損益表列「單季、去年同季、累計、去年累計」：第 3 欄等於 API 累計值才取第 1 欄。"""
    found = set()
    for text in pdfs:
        for line in text.split("\n"):
            values = amount.findall(line)
            if len(values) == 4 and not signed.search(line) and _number(values[2]) == cumulative:
                found.add(_number(values[0]))
    return found


def _with_margin(values: dict) -> dict:
    revenue, gross = values.get("revenue"), values.get("gross")
    if revenue is not None and revenue > 0 and gross is not None:
        values["margin"] = (gross / revenue * 100).quantize(Decimal("0.1"), ROUND_HALF_UP)
    return values


def tw_columns(year: int, quarter: int, api: str, previous: str, pdfs: list[str],
               lang: str) -> list[tuple[str, dict]]:
    """台股一季的欄位 [(欄名, {列: 值})]；金額換成「元」。"""
    ytd, single = {}, {}
    # EPS 單季不可用相減，只認 PDF
    for row, label in (("revenue", "營業收入"), ("gross", "營業毛利（毛損）"),
                       ("eps", r"基本每股盈餘（元[^）]*）")):
        total = _api(api, label)
        if total is None:
            continue
        unit = 1 if row == "eps" else 1000  # 仟元
        ytd[row] = total * unit
        if quarter == 1:
            single[row] = total * unit
            continue
        if row == "eps":
            candidates = _pdf_quarter(pdfs, total, _EPS_RE, _SIGNED_EPS_RE)
        else:
            candidates = _pdf_quarter(pdfs, total, _AMOUNT_RE, _SIGNED_RE) if total > 0 else set()
            if (before := _api(previous, label)) is not None:
                candidates.add(total - before)
        if (value := _only(candidates)) is not None:
            single[row] = value * unit
    columns = [(t(lang, "figures_single", year=year, quarter=quarter), _with_margin(single))]
    if quarter > 1:
        columns.append((t(lang, "figures_ytd", year=year, month=quarter * 3), _with_margin(ytd)))
    return columns


def us_columns(year: int, quarter: int, text: str, period_end: str | None,
               lang: str) -> list[tuple[str, dict]]:
    """美股一季：只收 USD、期間 60～100 天（單季），且期末日一致的項目。"""
    found: dict[str, set[tuple[Decimal, str]]] = {}
    for row, name, unit in (("revenue", "營業收入", "USD"), ("gross", "毛利", "USD"),
                            ("eps", "每股盈餘（稀釋）", "USD/股")):
        for value, start, end in re.findall(_XBRL.format(name=name, unit=unit), text, re.M):
            days = (dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days
            if 60 <= days <= 100 and period_end in (None, end):
                found.setdefault(row, set()).add((_number(value), end))
    # 期末日以財報期末為準；沒有就取各項中最晚者
    latest = period_end or max((end for items in found.values() for _, end in items), default=None)
    values = {row: value for row, items in found.items()
              if (value := _only({v for v, end in items if end == latest})) is not None}
    header = f"FY{year} Q{quarter}"
    if values:
        header += t(lang, "quarter_end", end=latest)
    return [(header, _with_margin(values))]


def _cell(row: str, value: Decimal | None, tw: bool, lang: str) -> str:
    if value is None:
        return "—"
    if row == "margin":
        return f"{value}%"
    currency = "NT$" if tw else "US$"
    if row == "eps":
        if lang == "en":
            return f"{currency}{value}"
        return f"{value} {'元' if tw else '美元'}"
    if lang == "en":
        return f"{currency}{value / 10**6:,.2f} million"
    return f"{value / 10**8:,.2f} {'億元' if tw else '億美元'}"


def render(company: str, quarters: list[list[tuple[str, dict]]], tw: bool, used_pdf: bool,
           lang: str) -> str:
    """各季欄位組成 markdown 表；營收與 EPS 都沒有回空字串。"""
    columns = []
    for group in quarters:
        # 整欄皆缺不印；但每一季至少留一欄
        columns += [c for c in group if c[1]] or group[:1]
    if not any("revenue" in v or "eps" in v for _, v in columns):
        return ""
    lines = [t(lang, "figures_title_tw" if tw else "figures_title_us", company=company), "",
             "| " + " | ".join([t(lang, "figures_item"), *(h for h, _ in columns)]) + " |",
             "|---" * (len(columns) + 1) + "|"]
    missing = False
    for row in _ROWS:
        if not any(row in values for _, values in columns):
            continue
        label = t(lang, f"figures_{row}" if row != "eps" else f"figures_eps_{'tw' if tw else 'us'}")
        cells = [_cell(row, values.get(row), tw, lang) for _, values in columns]
        missing = missing or "—" in cells
        lines.append("| " + " | ".join([label, *cells]) + " |")
    source = ("figures_source_tw_pdf" if used_pdf else "figures_source_tw") if tw else "figures_source_us"
    note = t(lang, source) + (t(lang, "figures_missing") if missing else "")
    return "\n".join([*lines, "", note])

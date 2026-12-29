"""期間處理。

指名季度檢索：從問句認出指名的季別、由來源名稱判斷季別，讓檢索能限定在該季來源
（向量相似度分不出季別）。
訂單金額的期間更正：模型偶爾把單季值寫成「過去 12 個月」，prompt 端擋不住，改在生成後修。
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from decimal import Decimal
from typing import NamedTuple

_QUARTER_NUM = {"一": 1, "二": 2, "三": 3, "四": 4,
                "first": 1, "second": 2, "third": 3, "fourth": 4}
_RELATIVE_YEAR = {"今年": 0, "去年": -1, "前年": -2, "this year": 0, "last year": -1}
# 年度可在季別前（2026 Q2、115 年第 2 季、FY27 Q2）或後（Q2 2026、Q2 FY27）；
# 沒有年度時 Q 前面不可黏英數字（2Q26）。兩位數年度只認緊接在 FY 後的
_NAMED_QUARTER = re.compile(
    r"(?:(?:(?<![A-Za-z])FY\s?(?P<fy>(?:20)?\d\d)(?!\d)"
    r"|(?:(?<![A-Za-z])fiscal(?:\s+year)?\s+)?(?<!\d)(?P<year>20\d\d|1\d\d|今年|去年|前年)"
    r"\s*(?:(?:財政?|會計)?年度?)?)\s*的?\s*|(?<![A-Za-z\d]))"
    r"(?:Q(?P<q>[1-4])(?!\d)|第\s*(?P<zh>[1-4一二三四])\s*季"
    r"|(?P<en>first|second|third|fourth)[\s-]+quarter)"
    r"(?:\s*(?:of\s+)?(?:FY\s?(?P<fy_after>(?:20)?\d\d)(?!\d)"
    r"|(?:fiscal(?:\s+year)?\s+)?(?P<year_after>20\d\d(?!\d)|this year|last year)))?", re.I)


def fiscal_period(form: str, report_date: str | None, fiscal_year_end: str | None,
                  fy=None, fp=None) -> dict:
    """美股申報的財報期間（公司自己的會計年度）；推不出來回 {}。

    fy/fp 是 SEC 官方值（XBRL），有就直接用；沒有才由期末日與會計年度結束日（"MMDD"）推算。
    """
    if form not in ("10-Q", "10-K", "6-K", "20-F"):
        return {}
    try:
        end = dt.date.fromisoformat(report_date or "")
    except ValueError:
        return {}
    quarter = {"Q1": 1, "Q2": 2, "Q3": 3, "Q4": 4, "FY": 4}.get(str(fp or "").upper())
    if str(fy or "").isdigit() and quarter:
        year = int(fy)
    else:
        try:
            month, day = int(fiscal_year_end[:2]), int(fiscal_year_end[2:])
            # 找期末日所屬年度的結束日；-20 天是 52/53 週制的容許值（年度可能跨到次月初）
            for year in (end.year - 1, end.year, end.year + 1):
                gap = (dt.date(year, month, min(day, 28)) - end).days
                if gap >= -20:
                    break
        except (TypeError, ValueError):
            return {}
        quarter = 4 - round(gap / 91.3)
        if not 1 <= quarter <= 4:
            return {}
    return {"fiscal_year": year, "fiscal_quarter": quarter, "period_end": end}


def named_quarters(question: str, company: str,
                   this_year: int | None = None) -> list[tuple[int | None, int]]:
    """問句指名的（年, 季），沒寫年度為 None；「前三季」「近兩季」「最新一季」不算指名。

    this_year 是「今年／去年」的基準（美股傳當前會計年度），預設日曆年。
    """
    found: list[tuple[int | None, int]] = []
    year = None  # 「2026 Q1 和 Q3」後者沿用前一個年度
    for m in _NAMED_QUARTER.finditer(question):
        number = (m["q"] or m["zh"] or m["en"]).lower()
        fy = m["fy"] or m["fy_after"]
        text = (m["year"] or m["year_after"] or "").lower()
        if text == company:  # 代號 2027、2049 長得像年份
            text = ""
        if fy:
            year = int(fy) % 100 + 2000
        elif text in _RELATIVE_YEAR:
            year = (this_year or dt.date.today().year) + _RELATIVE_YEAR[text]
        elif text:
            year = int(text) + (1911 if len(text) == 3 else 0)  # 3 碼是民國年
        found.append((year, _QUARTER_NUM.get(number) or int(number)))
    return list(dict.fromkeys(found))


_EACH_QUARTER = re.compile(r"(?:每一?|各|逐)個?季|歷季|(?:each|every|all|by)\s+quarters?\b", re.I)
_FIRST_HALF = re.compile(r"上半年|first half|\bH1\b", re.I)
_SECOND_HALF = re.compile(r"下半年|second half|\bH2\b", re.I)
_NINE_MONTHS = re.compile(r"前[三3]季|first three quarters|(?:first )?nine months", re.I)
_QOQ = re.compile(r"季[增減]|季成長|[上前]一?季(?!度?財報)|QoQ|quarter[- ]over[- ]quarter|(?:previous|prior) quarter", re.I)
_YOY = re.compile(r"年[增減]|年成長|去年同[期季]|YoY|year[- ]over[- ]year|year[- ]ago"
                  r"|same (?:quarter|period) last year", re.I)

_YEAR = re.compile(
    r"(?<![A-Za-z])FY\s?(?P<fy>(?:20)?\d\d)(?!\d)|(?<!\d)(?P<year>20\d\d)(?![\d/\-])"
    r"|(?<!\d)(?P<roc>1[1-4]\d)(?=\s*年)|(?P<rel>今年|去年(?!同)|前年|this year|last year)", re.I)
_WHOLE_YEAR = re.compile(r"全年|整年|年度|年報|full[- ]year|annual|whole year", re.I)
_PART_YEAR = re.compile(r"[上下]半年|Q[1-4]|季|月|最新|目前|至今|累計|quarter|half|latest|to date", re.I)
_FORECAST = re.compile(r"展望|預估|預期|預測|預計|財測|目標|forecast|outlook|guidance|estimate|expect", re.I)
_LACKING = re.compile(r"缺乏|缺少|沒有|無法|未提供|未包含|尚無|並無|\b(?:no|not|lacks?|lacking|missing|without)\b", re.I)
_CLAUSE = re.compile(r"，|,\s")
# 「115 年（2026 年）第 2 季」「2026 年（115 年）第 2 季」：同一年寫兩次，只留西元
_TWO_YEARS = re.compile(r"1[1-4]\d\s*年\s*[（(]\s*(20\d\d)\s*年?\s*[）)]|(20\d\d)\s*年?\s*[（(]\s*1[1-4]\d\s*年\s*[）)]")
_COMPARED = re.compile(r"(?:比|較|跟|與|than|versus|vs\.?|to|from|over)\s*$", re.I)


def _year_of(m: re.Match, this_year: int | None) -> int:
    if m["fy"]:
        return int(m["fy"]) % 100 + 2000
    if m["rel"]:
        return (this_year or dt.date.today().year) + _RELATIVE_YEAR[m["rel"].lower()]
    return int(m["year"]) if m["year"] else int(m["roc"]) + 1911


def named_years(question: str, company: str,
                this_year: int | None = None) -> list[tuple[int | None, bool]]:
    """問句指名的（年, 是否問全年），不含指名季度的部分；只寫「全年」時年為 None。

    問預估、單月、「2025 年增」「比去年」都不算問那一年的財報。
    """
    text = _NAMED_QUARTER.sub(" ", question)
    text = re.sub(rf"(?<!\d){re.escape(company)}(?!\d)", " ", text)
    if _FORECAST.search(text):
        return []
    whole = bool(_WHOLE_YEAR.search(text))
    part = bool(_PART_YEAR.search(question))
    years = []
    for m in _YEAR.finditer(text):
        if re.match(r"\s*年?(?:增|減|\s*\d{1,2}\s*月)", text[m.end():]):
            continue
        if m["rel"] and _COMPARED.search(text[:m.start()]):
            continue
        if not whole and (m["rel"] or "").lower() in ("今年", "this year"):
            continue  # 「今年營收如何」答最新一季即可
        year = _year_of(m, this_year)
        if year <= (this_year or dt.date.today().year):
            years.append((year, whole or not part))
    if not years and whole and not _YEAR.search(text):
        years = [(None, True)]
    return list(dict.fromkeys(years))


def asks_quarters(question: str, company: str) -> bool:
    """問句有沒有指到特定季度，含「每一季」「上半年」「前三季」。"""
    return bool(named_quarters(question, company)) or any(
        p.search(question) for p in (_EACH_QUARTER, _FIRST_HALF, _SECOND_HALF, _NINE_MONTHS))


def asked_quarters(question: str, company: str, keys: Iterable[tuple[int, int]],
                   this_year: int | None = None) -> tuple[list, list[tuple[int, int]]]:
    """回答要用到的季度 -> (問到的 (年, 季), 算季增、年增要比較的 (年, 季))。

    keys 是庫內有的季度。半年、前三季取累計到該季的財報；「每一季」只列到庫內最新一季。
    沒寫年度取庫內最新的該季，庫內沒有時年為 None。
    """
    keys = set(keys)
    latest = max(keys, default=None)
    asked = [(max((k[0] for k in keys if k[1] == q), default=None) if y is None else y, q)
             for y, q in named_quarters(question, company, this_year)]
    if not latest:
        return asked, []
    text = re.sub(rf"(?<!\d){re.escape(company)}(?!\d)", " ", _NAMED_QUARTER.sub(" ", question))
    years = [_year_of(m, this_year) for m in _YEAR.finditer(text) if not _COMPARED.search(text[:m.start()])]
    for year in dict.fromkeys(years or [asked[0][0] if asked and asked[0][0] else latest[0]]):
        if _EACH_QUARTER.search(text):
            asked += [(year, q) for q in range(1, 5) if (year, q) <= latest]
        if _FIRST_HALF.search(text):
            asked.append((year, 2))
        if _SECOND_HALF.search(text):
            asked += [(year, q) for q in (3, 4) if (year, q) <= latest]
        if _NINE_MONTHS.search(text):
            asked.append((year, 3))
    asked = list(dict.fromkeys(asked))
    compared: list[tuple[int, int]] = []
    # 「預估季增」問的是還沒公布的季度；三季以上的表本身就看得出趨勢
    if len(asked) <= 2 and not _FORECAST.search(question):
        for year, quarter in asked or [latest]:
            if year and _QOQ.search(text):
                compared.append((year, quarter - 1) if quarter > 1 else (year - 1, 4))
            if year and _YOY.search(text):
                compared.append((year - 1, quarter))
    return asked, [k for k in dict.fromkeys(compared) if k not in asked]


class Segment(NamedTuple):
    text: str
    period: tuple[int, int] | None  # 庫內的 (年, 季)；庫內沒有的期間為 None
    start: int  # 連同期間標籤在回答中的起訖
    end: int
    sentence: str


def misdated_segments(answer: str, available: dict) -> list[str]:
    """回答中掛在「庫內沒有的期間」名下的文字片段，供核對其中的數字。"""
    return [s.text for s in _period_segments(answer, available) if s.period is None]


def quarter_segments(answer: str, available: dict) -> list[Segment]:
    """回答中掛在庫內某一季名下的文字片段。"""
    return [s for s in _period_segments(answer, available) if s.period]


def _period_segments(answer: str, available: dict) -> list[Segment]:
    """回答中每個期間名下的文字片段；判斷不了的期間不列。

    available 是庫內有的 {(年, 季): 期末日}。數字算在同一句裡前一個期間名下；期間寫在
    數字後的括號裡則算前面那段。「較 2025 年同期」是比較基準，不算；「缺乏 2025 Q2 數據，
    但近期毛利率…」已說明沒有該期間，後面分句的數字也不算。
    """
    ends = {end.year for end in available.values() if end}  # 美股回答常改寫日曆年
    years = {y for y, _ in available}

    def period_of(m: re.Match, year: int | None, quarter: int | None, after: str):
        """庫內的 (年, 季)；庫內沒有的期間回 None；其餘回 False。"""
        if year is None or (year in ends and "FY" not in m[0].upper()):
            return False
        if quarter:
            return (year, quarter) if (year, quarter) in available else None
        whole = re.match(r"\s*年?\s*(?:全年|整年|年度|full[- ]year)", after, re.I)
        return None if year not in years or (whole and (year, 4) not in available) else False

    found = []
    answer = _TWO_YEARS.sub(lambda m: f"{m[1] or m[2]} 年".ljust(len(m[0])), answer)  # 補空白，位置不變
    cuts = [(0, 0), *(m.span() for m in re.finditer(r"[。！？；;\n]|(?<=[.!?])\s+", answer)), (len(answer),) * 2]
    for (_, base), (stop, _) in zip(cuts, cuts[1:], strict=False):
        line = answer[base:stop]
        marks = []  # (起, 訖, 期間)
        named = [(m, *named_quarters(m[0], "")[0]) for m in _NAMED_QUARTER.finditer(line)]
        # 「2026 年上半年 A，第 2 季 B」：整句只提到一個年份時，沒寫年份的季別就是那一年
        mentioned = {y for _, y, _ in named if y} | {_year_of(m, None) for m in _YEAR.finditer(line)}
        only_year = next(iter(mentioned)) if len(mentioned) == 1 else None
        for m, year, quarter in named:
            marks.append((m.start(), m.end(), period_of(m, year or only_year, quarter, "")))
        for m in _YEAR.finditer(line):
            if not any(start <= m.start() < end for start, end, _ in marks):
                marks.append((m.start(), m.end(),
                              period_of(m, _year_of(m, None), None, line[m.end():])))
        marks = sorted((m for m in marks if not _COMPARED.search(line[:m[0]])), key=lambda m: m[:2])
        for i, (start, end, period) in enumerate(marks):
            in_brackets = line[:start].rstrip().endswith(("（", "("))
            previous = marks[i - 1][1] if i else 0
            following = marks[i + 1][0] if i + 1 < len(marks) else len(line)
            if period is False:
                continue
            if in_brackets:
                found.append(Segment(line[previous:start], period, base + previous, base + end, line))
                continue
            rest = _CLAUSE.split(line[end:following])[0]
            lacking = _LACKING.search(_CLAUSE.split(line[:start])[-1] + rest)
            text = rest if lacking else line[end:following]
            found.append(Segment(text, period, base + start, base + end + len(text), line))
    return found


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

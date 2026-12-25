"""指名季度檢索的 A/B 評測：問「2330 2026 Q2 EPS」這類問句時撈不撈得到該季的答案段落。

每題在同一容器比較兩種結果（皆走 retrieve_context，即送進 agent 的內容）：
  off  停用指名季度檢索（graph._named_quarter_docs 回 []）
  on   啟用

只計指名季度來源的塊，內容符合答案科目 regex 才算命中：
  P  PDF 段落命中
  A  任一來源（含 TWSE-API）命中

DB 未對 host 開 port，需在 app container 內執行：
    docker exec finance_ai_assistant_app python tests/eval_named_quarter.py
"""
import re
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import graph
from src.periods import named_quarters, source_quarter
from src.vectorstore import list_sources

# (問題, 公司, 答案科目 regex)
CASES = [
    ("2330 2026 Q2 EPS", "2330", "每股盈餘"),
    ("台積電 2026 Q2 每股盈餘是多少？", "2330", "每股盈餘"),
    ("台積電 2026 年第一季 EPS？", "2330", "earnings per share|basic eps"),
    ("台積電 2026 年第一季毛利率多少？", "2330", "gross profit"),
    ("台積電 2026 Q2 毛利率", "2330", "營業毛利"),
    ("台積電 2026 Q2 營收", "2330", "營業收入"),
    ("TSMC Q2 2026 gross margin", "2330", "營業毛利"),
    ("鴻海 115 年第 2 季每股盈餘", "2317", "每股盈餘"),
    ("鴻海 2026 Q2 EPS", "2317", "每股盈餘"),
    ("鴻海第二季毛利", "2317", "營業毛利"),
    ("鴻海 2026 Q2 存貨", "2317", "存貨"),
    ("聯發科 2026 Q2 研發費用", "2454", "研究發展費用"),
    ("聯發科 2026 Q2 EPS", "2454", "每股盈餘|earnings per share"),
    ("大立光 2026 Q2 EPS", "3008", "每股盈餘"),
    ("台達電 2026 Q2 EPS", "2308", "每股盈餘"),
    ("瑞昱 2026 Q2 毛利率", "2379", "營業毛利"),
]


def target_sources(question: str, company: str) -> set[str]:
    """指名季度的來源；沒寫年度取庫內最新的該季。"""
    sources = [r["source"] for r in list_sources("financial_report", company)]
    by_quarter = {s: k for s in sources if (k := source_quarter(s))}
    wanted = set()
    for year, quarter in named_quarters(question, company):
        keys = [k for k in by_quarter.values() if k[1] == quarter and year in (None, k[0])]
        if keys:
            wanted |= {s for s, k in by_quarter.items() if k == max(keys)}
    return wanted


def run(question: str, company: str, pattern: str, wanted: set[str]) -> tuple[bool, bool, float]:
    graph._clear_embedding_cache()  # 兩臂都從冷快取量起，耗時才可比
    started = time.monotonic()
    docs = graph.retrieve_context(question, company, "financial_report")
    elapsed = time.monotonic() - started
    hits = [d["source"] for d in docs
            if d["source"] in wanted and re.search(pattern, d["content"], re.I)]
    return any(not s.startswith("TWSE-API:") for s in hits), bool(hits), elapsed


def main() -> None:
    enabled = graph._named_quarter_docs
    arms = {"off": lambda *args: [], "on": enabled}
    results: dict[str, list] = {name: [] for name in arms}
    for question, company, pattern in CASES:
        wanted = target_sources(question, company)
        cells = []
        for name, func in arms.items():
            graph._named_quarter_docs = func
            pdf, any_hit, elapsed = run(question, company, pattern, wanted)
            results[name].append((pdf, any_hit, elapsed))
            cells.append(f"{name}: {'P' if pdf else '-'}{'A' if any_hit else '-'} {elapsed:.2f}s")
        print(f"{question} | {' | '.join(cells)}")
    graph._named_quarter_docs = enabled
    for name, rows in results.items():
        print(f"{name}: PDF {sum(r[0] for r in rows)}/{len(rows)}、"
              f"任一 {sum(r[1] for r in rows)}/{len(rows)}、"
              f"中位耗時 {statistics.median(r[2] for r in rows):.2f}s")


if __name__ == "__main__":
    main()

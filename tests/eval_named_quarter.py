"""指名季度檢索的 A/B 評測：問「2330 2026 Q2 EPS」這類問句時撈不撈得到該季的答案段落。

每題在同一容器比較兩種結果（皆走 retrieve_context，即送進 agent 的內容）：
  off  停用指名季度檢索（graph._named_quarter_docs 回 []）
  on   啟用

只計指名季度來源的塊，內容符合答案科目 regex 才算命中：
  P  全文段落命中（台股 PDF、美股 EDGAR）
  A  任一來源（含 TWSE-API、SEC-XBRL）命中
台股與美股分開統計。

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
from src.tickers import is_tw_ticker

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
    ("NVDA FY2027 Q3 營收", "NVDA", "營業收入|total revenue|revenue"),
    ("NVDA FY2027 Q1 data center revenue", "NVDA", "data center"),
    ("NVDA 第二季 EPS", "NVDA", "每股盈餘|per share"),
    ("AAPL FY2026 Q2 gross margin", "AAPL", "gross margin"),
    ("Apple Q3 2026 EPS", "AAPL", "每股盈餘|per share"),
    ("MSFT FY2026 Q3 營業利益", "MSFT", "營業利益|operating income"),
    ("MSFT 2027 財年第一季 EPS", "MSFT", "每股盈餘|per share"),
    ("TSM Q3 2026 gross profit", "TSM", "gross profit"),
    ("ASML 2026 Q2 net sales", "ASML", "net sales"),
    ("DELL FY27 Q2 revenue", "DELL", "營業收入|revenue"),
]


def run(question: str, company: str, pattern: str, wanted: set[str]) -> tuple[bool, bool, float]:
    graph._clear_embedding_cache()  # 兩臂都從冷快取量起，耗時才可比
    started = time.monotonic()
    docs = graph.retrieve_context(question, company, "financial_report")
    elapsed = time.monotonic() - started
    hits = [d["source"] for d in docs
            if d["source"] in wanted and re.search(pattern, d["content"], re.I)]
    text_hit = any(not s.startswith(("TWSE-API:", "SEC-XBRL:")) for s in hits)
    return text_hit, bool(hits), elapsed


def main() -> None:
    enabled = graph._named_quarter_docs
    arms = {"off": lambda *args: [], "on": enabled}
    results: dict[str, list] = {name: [] for name in arms}
    for question, company, pattern in CASES:
        wanted = set(graph._resolve_quarters(question, company)[0])
        cells = []
        for name, func in arms.items():
            graph._named_quarter_docs = func
            pdf, any_hit, elapsed = run(question, company, pattern, wanted)
            results[name].append((pdf, any_hit, elapsed, is_tw_ticker(company)))
            cells.append(f"{name}: {'P' if pdf else '-'}{'A' if any_hit else '-'} {elapsed:.2f}s")
        print(f"{question} | {' | '.join(cells)}")
    graph._named_quarter_docs = enabled
    for name, all_rows in results.items():
        for market, tw in (("台股", True), ("美股", False)):
            rows = [r for r in all_rows if r[3] is tw]
            print(f"{name} {market}: 全文 {sum(r[0] for r in rows)}/{len(rows)}、"
                  f"任一 {sum(r[1] for r in rows)}/{len(rows)}、"
                  f"中位耗時 {statistics.median(r[2] for r in rows):.2f}s")


if __name__ == "__main__":
    main()

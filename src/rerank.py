"""用 cross-encoder（bge-reranker-v2-m3）重排向量檢索候選。服務掛了就退回向量排序。"""
from __future__ import annotations

import logging
import math
import time

import requests

from . import config
from .logging_setup import log_duration

log = logging.getLogger("rerank")


def rerank(question: str, docs: list[dict], top_k: int) -> list[dict]:
    """依相關性重排 docs 取前 top_k；未啟用或任何失敗都回向量排序的前 top_k，不拋出。

    分數只用來排序、不寫回 dict：它不能當門檻用，也不該流進 LLM。
    """
    if not config.RERANK_URL or len(docs) < 2:
        return docs[:top_k]

    started = time.monotonic()
    mode, result = "vector", docs[:top_k]
    try:
        r = requests.post(
            config.RERANK_URL,
            json={"query": question, "documents": [d["content"] for d in docs]},
            headers={"Authorization": f"Bearer {config.RERANK_API_KEY}"} if config.RERANK_API_KEY else None,
            timeout=config.RERANK_TIMEOUT_SECONDS,
        )
        r.raise_for_status()
        scores = r.json()["results"]
        if sorted(s["index"] for s in scores) != list(range(len(docs))):
            raise ValueError("index 不完整或重複")
        # NaN 與任何值比較皆為 False，排序結果會失去意義
        if not all(math.isfinite(s["relevance_score"]) for s in scores):
            raise ValueError("分數不是有限數值")
        ranked = sorted(scores, key=lambda s: s["relevance_score"], reverse=True)
        mode, result = "rerank", [docs[s["index"]] for s in ranked[:top_k]]
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
        # 只記錯誤類型：問句與 chunk 內容不進 log
        status = getattr(getattr(e, "response", None), "status_code", None)
        hint = ("，請確認 RERANK_API_KEY" if status == 401
                else "，請確認重排服務已啟動、IP 是否改變"
                if isinstance(e, (requests.ConnectionError, requests.Timeout)) else "")
        log.warning("rerank 失敗，退回向量排序%s", hint, extra={"fields": {
            "node": "retrieve", "error": type(e).__name__, "status": status}})
    log_duration(log, "rerank", started, node="retrieve", mode=mode, candidates=len(docs))
    return result

"""自檢 rerank 與它在 retrieve_context 的接線，不碰真實網路 / DB。"""
from unittest.mock import MagicMock

import pytest
import requests

import src.graph as graph
import src.rerank as rr

URL = "http://rerank.test/v1/rerank"
DOCS = [{"id": i, "content": f"c{i}"} for i in range(4)]


def _response(results):
    resp = MagicMock()
    resp.json.return_value = {"results": results}
    return resp


def _scores(*scores):
    return [{"index": i, "relevance_score": s} for i, s in enumerate(scores)]


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setattr(rr.config, "RERANK_URL", URL)


@pytest.fixture
def post(monkeypatch):
    mock = MagicMock()
    monkeypatch.setattr(rr.requests, "post", mock)
    return mock


def test_reorders_and_truncates(post):
    post.return_value = _response(_scores(0.1, 3.0, -2.0, 1.5))
    assert [d["id"] for d in rr.rerank("q", DOCS, 3)] == [1, 3, 0]
    assert post.call_args.kwargs["json"] == {"query": "q", "documents": ["c0", "c1", "c2", "c3"]}
    assert all(set(d) == {"id", "content"} for d in DOCS)  # 分數不寫回


def _http_error():
    resp = _response(_scores(1, 2, 3, 4))
    resp.raise_for_status.side_effect = requests.HTTPError("500")
    return resp


@pytest.mark.parametrize("outcome", [
    requests.Timeout(),
    _http_error(),
    _response([{"index": i} for i in range(4)]),
    _response([{"index": 0, "relevance_score": 1.0}] * 4),
    _response(_scores(1.0, float("nan"), 2.0, 3.0)),
], ids=["timeout", "http", "missing-key", "duplicate-index", "nan"])
def test_failure_falls_back_to_vector_order(post, caplog, outcome):
    post.side_effect = [outcome]
    assert rr.rerank("機密問句", DOCS, 2) == DOCS[:2]
    assert "失敗" in caplog.text
    assert "機密問句" not in caplog.text


def test_no_request_when_disabled_or_single(post, monkeypatch):
    assert rr.rerank("q", DOCS[:1], 5) == DOCS[:1]
    monkeypatch.setattr(rr.config, "RERANK_URL", "")
    assert rr.rerank("q", DOCS, 2) == DOCS[:2]
    post.assert_not_called()


# --- retrieve_context 接線 ---
@pytest.fixture
def searches(monkeypatch, post):
    calls = []

    def fake_search(_vector, **kwargs):
        calls.append(kwargs)
        if kwargs.get("latest_source_only"):
            return [{"id": 100, "doc_type": "financial_report", "content": "latest"}]
        doc_type = kwargs.get("doc_type") or "news"
        base = 200 if kwargs.get("top_k") == 3 else 0
        return [{"id": base + i, "doc_type": doc_type, "content": f"c{i}"}
                for i in range(kwargs.get("top_k", 5))]

    # 重排結果為向量順序的反序
    post.side_effect = lambda *_a, **kw: _response(_scores(*range(len(kw["json"]["documents"]))))
    monkeypatch.setattr(graph, "similarity_search", fake_search)
    monkeypatch.setattr(graph, "_embed_query_cached", lambda _q: ([1.0], False))
    monkeypatch.setattr(graph.pool, "get_stats", lambda: {})
    monkeypatch.setattr(graph.config, "RERANK_CANDIDATES", 10)
    return calls


def _primary(calls):
    return [c for c in calls if not c.get("latest_source_only") and c.get("top_k") != 3]


@pytest.mark.parametrize("parallel", [True, False])
def test_financial_report_is_reranked_and_latest_stays_first(monkeypatch, searches, post, parallel):
    monkeypatch.setattr(graph.config, "RETRIEVE_PARALLEL", parallel)
    out = graph.retrieve_context("q", company="AAPL", doc_type="financial_report")
    assert [c["top_k"] for c in _primary(searches)] == [10]
    post.assert_called_once()
    # 最新財報席位、重排後的前 5、補的 3 條新聞
    assert [d["id"] for d in out] == [100, 9, 8, 7, 6, 5, 200, 201, 202]


@pytest.mark.parametrize("parallel", [True, False])
@pytest.mark.parametrize("doc_type", ["news", None])
def test_other_doc_types_not_reranked(monkeypatch, searches, post, parallel, doc_type):
    monkeypatch.setattr(graph.config, "RETRIEVE_PARALLEL", parallel)
    graph.retrieve_context("q", company="AAPL", doc_type=doc_type)
    assert all("top_k" not in c for c in _primary(searches))
    post.assert_not_called()


@pytest.mark.parametrize("parallel", [True, False])
def test_disabled_passes_no_top_k(monkeypatch, searches, post, parallel):
    monkeypatch.setattr(graph.config, "RETRIEVE_PARALLEL", parallel)
    monkeypatch.setattr(graph.config, "RERANK_URL", "")
    graph.retrieve_context("q", company="AAPL", doc_type="financial_report")
    assert all("top_k" not in c for c in _primary(searches))
    post.assert_not_called()


@pytest.mark.parametrize("key,expected", [("", None), ("k", {"Authorization": "Bearer k"})])
def test_api_key_header(monkeypatch, post, key, expected):
    monkeypatch.setattr(rr.config, "RERANK_API_KEY", key)
    post.return_value = _response(_scores(0.1, 3.0, -2.0, 1.5))
    rr.rerank("q", DOCS, 2)
    assert post.call_args.kwargs["headers"] == expected


def test_auth_failure_names_the_key(post, caplog):
    err = requests.HTTPError("401", response=MagicMock(status_code=401))
    post.side_effect = err
    assert rr.rerank("q", DOCS, 2) == DOCS[:2]
    assert "RERANK_API_KEY" in caplog.text

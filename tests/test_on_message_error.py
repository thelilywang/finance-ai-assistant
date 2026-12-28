"""on_message 在串流途中例外時的收尾行為。

重試只涵蓋連線被拒，其餘例外必須在 on_message 內收尾：關閉 step、
顯示 answer_failed（保留已串出的部分內容），且不寫入 history。
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import ollama
import pytest

from src import app, graph
from src.graph import failure_key
from src.i18n import t


class _Session:
    def __init__(self, data):
        self.data = data

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


def _setup(monkeypatch, stream):
    sent, closed = [], []
    session = _Session({"graph": object(), "history": [], "lang_setting": "zh",
                        "browser_lang": "zh", "model": None})

    class FakeMessage:
        def __init__(self, content=""):
            self.content = content

        async def stream_token(self, token):
            self.content += token

        async def send(self):
            sent.append(self)

    class FakeTracker:
        def __init__(self, *a, **k):
            pass

        async def start(self):
            pass

        async def close(self):
            closed.append(True)

    monkeypatch.setattr(app.cl, "user_session", session)
    monkeypatch.setattr(app.cl, "Message", FakeMessage)
    monkeypatch.setattr(app, "_StepTracker", FakeTracker)
    monkeypatch.setattr(app, "_stream_answer", stream)
    return session, sent, closed


def _run():
    asyncio.run(app.on_message(SimpleNamespace(content="2330 營收？")))


def test_stream_failure_sends_notice_without_history(monkeypatch):
    async def stream(state, msg, tracker):
        raise httpx.ConnectError("refused")

    session, sent, closed = _setup(monkeypatch, stream)
    _run()
    assert [m.content for m in sent] == [t("zh", "model_unreachable")]
    assert session.data["history"] == []
    assert closed == [True]


def test_stream_failure_keeps_partial_content(monkeypatch):
    # 已串出的部分內容要保留，錯誤提示接在後面
    async def stream(state, msg, tracker):
        await msg.stream_token("部分內容")
        raise httpx.ConnectError("refused")

    session, sent, closed = _setup(monkeypatch, stream)
    _run()
    assert sent[0].content == "部分內容\n\n" + t("zh", "model_unreachable")
    assert session.data["history"] == []


@pytest.mark.parametrize("exc,key", [
    (ollama.ResponseError("no", 401), "model_auth_failed"),
    (ollama.ResponseError("missing", 404), "answer_failed"),
    (httpx.ConnectTimeout("t"), "model_unreachable"),
    (ConnectionError("refused"), "model_unreachable"),
    (httpx.ReadTimeout("t"), "answer_failed"),
])
def test_failure_key(exc, key):
    assert failure_key(exc) == key


@pytest.mark.parametrize("exc", [ollama.ResponseError("unauthorized", 401), httpx.ConnectTimeout("t")])
def test_extract_filters_does_not_hide_host_failure(monkeypatch, exc):
    """抽取節點的降級不能吞掉 key 錯／連不上，否則使用者只看到「沒能辨識出哪家公司」。"""
    llm = MagicMock()
    llm.invoke.side_effect = exc
    monkeypatch.setattr(graph, "_llms", lambda model: {"filters": llm})
    with pytest.raises(type(exc)):
        graph.extract_filters({"question": "台股 2330 財報的每股盈餘多少？"})


def test_market_pick_reruns_with_rewritten_question(monkeypatch):
    # 追問「那 2330 呢？」改寫後才有期間與指標，按下市場按鈕重跑時不可退回原句
    seen = []

    async def stream(state, msg, tracker):
        seen.append(state)
        if len(seen) == 1:
            return {**state, "question": "台積電 2026 Q2 營收？", "companies": ["2330"], "ask_market": True}
        raise httpx.ConnectError("stop")

    async def pick(final_state, ui_lang):
        return "tw"

    _setup(monkeypatch, stream)
    monkeypatch.setattr(app, "_pick_market", pick)
    _run()
    assert seen[1]["question"] == "台積電 2026 Q2 營收？"
    assert (seen[1]["market"], seen[1]["market_confirmed"]) == ("tw", True)

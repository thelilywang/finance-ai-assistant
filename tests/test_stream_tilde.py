"""串流輸出的 ~ 要換成全形，否則前端會把成對的 ~ 之間畫上刪除線。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from src import app


def test_stream_replaces_tilde(monkeypatch):
    class Graph:
        async def astream(self, *a, **k):
            for text in ("8.40~10.03 美元，562.5 億", "~613.2 億"):
                yield "messages", (SimpleNamespace(content=text), {"langgraph_node": "generate"})
            yield "values", {"answer": "done"}

    session = {"graph": Graph()}
    monkeypatch.setattr(app, "cl", MagicMock(user_session=session))
    monkeypatch.setattr(app.tracing, "callbacks", lambda **k: {})
    msg = MagicMock(stream_token=AsyncMock())
    tracker = MagicMock(step=None, close=AsyncMock())
    assert asyncio.run(app._stream_answer({}, msg, tracker)) == {"answer": "done"}
    sent = "".join(c.args[0] for c in msg.stream_token.await_args_list)
    assert sent == "8.40～10.03 美元，562.5 億～613.2 億"

"""pytest 共用設定：測試的 log 寫進暫存目錄，不碰正式 data/logs。

src/app.py 在 import 時就會 setup_logging，stub 的假紀錄（如 eval_count=4096）
會混進正式 log，污染回測統計。必須在任何 src 模組 import 前設定。
"""
import os
import tempfile

import pytest

os.environ["LOG_DIR"] = tempfile.mkdtemp(prefix="pytest-logs-")


@pytest.fixture(autouse=True)
def _no_source_listing(monkeypatch):
    """generate 會列庫內來源組關鍵數字表；測試預設不碰 DB，需要的測試自行覆寫。"""
    import src.graph

    monkeypatch.setattr(src.graph, "list_sources", lambda *a, **k: [])
    monkeypatch.setattr(src.graph, "nt_thousand_sources", lambda *a, **k: set())

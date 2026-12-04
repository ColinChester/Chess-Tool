"""The page stamps its CSS/JS URLs with content hashes so browsers never mix
a new script with a stale stylesheet."""
import re

from fastapi.testclient import TestClient

import app as app_module


def test_index_stamps_asset_urls_with_content_hash():
    r = TestClient(app_module.app).get("/")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    for name in ("style.css", "app.js"):
        m = re.search(rf'/static/{re.escape(name)}\?v=([0-9a-f]{{10}})"', r.text)
        assert m, name
        assert m.group(1) == app_module._asset_version(name)


def test_asset_hash_changes_with_content(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "STATIC_DIR", tmp_path)
    (tmp_path / "x.css").write_text("a{}")
    first = app_module._asset_version("x.css")
    (tmp_path / "x.css").write_text("b{}")
    assert app_module._asset_version("x.css") != first

"""Row P13 of the owner's pending list (1 Dec 2026): the public health page
names the live build, so a deploy can be proven from outside instead of
inferred from timing. Render's own RENDER_GIT_COMMIT; anything that is not a
git commit id prints null, and a failure never breaks the health probe."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from web import main
from web.main import app

SHA = "79d9bcbd3770a7e1d40153d1f8346919638070e5"


def _health() -> dict:
    r = TestClient(app).get("/healthz")
    assert r.status_code == 200
    return r.json()


def test_the_live_commit_is_printed(monkeypatch):
    monkeypatch.setenv("RENDER_GIT_COMMIT", SHA)
    assert _health()["build_commit"] == SHA


def test_no_variable_prints_null_and_the_key_is_still_there(monkeypatch):
    monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)
    body = _health()
    assert "build_commit" in body and body["build_commit"] is None


@pytest.mark.parametrize("raw", ["main", "<script>alert(1)</script>", "79d9bcb main", "g" * 40])
def test_anything_that_is_not_a_commit_id_prints_null(monkeypatch, raw):
    monkeypatch.setenv("RENDER_GIT_COMMIT", raw)
    assert _health()["build_commit"] is None


def test_a_broken_read_never_breaks_the_probe(monkeypatch):
    def boom():
        raise RuntimeError("build id unreadable")
    monkeypatch.setattr(main, "_build_commit", boom)
    body = _health()
    assert body["ok"] is True and body["build_commit"] is None


def test_head_probe_still_answers(monkeypatch):
    monkeypatch.setenv("RENDER_GIT_COMMIT", SHA)
    assert TestClient(app).head("/healthz").status_code == 200

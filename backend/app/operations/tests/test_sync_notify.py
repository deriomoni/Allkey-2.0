"""Синхронизация после прогона и письма об уведомлениях КГД (владелец, 18.12.2026)."""
import subprocess
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.operations import mail as om
from app.operations.config import get_ops_settings
from app.operations.models import OpsNotifySent
from app.operations.tests.test_ops_tasks import AGENT, env  # noqa: F401


def test_agent_routes_need_token(env):
    client, hdr, *_ = env
    assert client.post("/api/ops/agent/sync").status_code == 404
    assert client.post("/api/ops/agent/sync", headers=hdr["owner"]).status_code == 404
    assert client.post("/api/ops/agent/notify", headers=hdr["staff"],
                       json={"slug": "alfa", "key": "1", "subject": "s", "body": "b"}).status_code == 404


def test_notify_dedup_and_unconfigured(env, monkeypatch):
    client, hdr, ids, db, *_ = env
    st = get_ops_settings()
    for k in ("ops_smtp_host", "ops_smtp_user", "ops_notify_email"):
        monkeypatch.setattr(st, k, "")
    r = client.post("/api/ops/agent/notify", headers=AGENT, json={"slug": "alfa", "key": "N-1", "subject": "Уведомление", "body": "текст"})
    assert r.json() == {"ok": False, "sent": False, "reason": "почта не настроена (OPS_SMTP_* в .env сервера)"}
    monkeypatch.setattr(st, "ops_smtp_host", "smtp.example")
    monkeypatch.setattr(st, "ops_smtp_user", "robot@example")
    monkeypatch.setattr(st, "ops_smtp_password", SecretStr("x"))
    monkeypatch.setattr(st, "ops_notify_email", "info@example")
    sent = []
    monkeypatch.setattr(om, "send", lambda subj, body, to=None: sent.append(subj))
    r = client.post("/api/ops/agent/notify", headers=AGENT, json={"slug": "alfa", "key": "N-1", "subject": "Уведомление", "body": "текст", "urgent": True})
    assert r.json()["sent"] is True and sent[0].startswith("СРОЧНО · ")
    r = client.post("/api/ops/agent/notify", headers=AGENT, json={"slug": "alfa", "key": "alfa:N-1", "subject": "Уведомление", "body": "текст"})
    assert r.json() == {"ok": True, "sent": False, "reason": "уже отправлено"}
    assert len(sent) == 1 and db.query(OpsNotifySent).count() == 1
    assert client.post("/api/ops/agent/notify", headers=AGENT, json={"slug": "nope", "key": "1", "subject": "s", "body": "b"}).status_code == 404


def _git(cwd, *a):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)


def test_sync_pulls_main_and_syncs(env, monkeypatch, tmp_path):
    client, hdr, ids, db, *_ = env
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    (work / "clients").mkdir()
    (work / "clients" / "README").write_text("x")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "init")
    _git(work, "push", "-q", "origin", "HEAD:main")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    _git(clone, "checkout", "-q", "-b", "prod-decisions")
    (work / "clients" / "new.txt").write_text("y")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "run")
    _git(work, "push", "-q", "origin", "HEAD:main")
    st = get_ops_settings()
    monkeypatch.setattr(st, "arty_ops_path", str(clone))
    monkeypatch.setattr(st, "ops_repo_branch", "prod-decisions")
    monkeypatch.setattr(st, "ops_repo_push", True)
    import app.operations.refresh as rf
    calls = []
    monkeypatch.setattr(rf, "sync_companies", lambda db: type("R", (), {"as_dict": lambda s: (calls.append("c"), {"ok": True})[1]})())
    monkeypatch.setattr(rf, "sync_skills", lambda db: type("R", (), {"as_dict": lambda s: (calls.append("s"), {"ok": True})[1]})())
    r = client.post("/api/ops/agent/sync", headers=AGENT).json()
    assert r["ok"] and r["head_before"] != r["head_after"] and r["pushed"] is True and calls == ["c", "s"]
    assert (clone / "clients" / "new.txt").exists()
    out = subprocess.run(["git", "-C", str(origin), "branch", "--list", "prod-decisions"], capture_output=True, text=True).stdout
    assert "prod-decisions" in out
    # не та ветка — стоп, сайт не синхронизируется
    _git(clone, "checkout", "-q", "main")
    calls.clear()
    r = client.post("/api/ops/agent/sync", headers=AGENT).json()
    assert r["ok"] is False and r["stage"] == "branch" and calls == []

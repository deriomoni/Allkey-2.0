"""Этап 2: серверный браузер (browserd подменён), состояния, токены, лимиты; этап 1 не трогается."""
import datetime as dt

import pytest
from pydantic import SecretStr

from app.operations import browser as ob
from app.operations.config import get_ops_settings
from app.operations.models import OpsBrowserSession, OpsCompany, OpsTask
from app.operations.tests.test_ops_tasks import AGENT, _open, env  # noqa: F401

URL = "https://host1c.kz/240940000090_vc05_bk/ru_RU/"
BTOKEN = "b" * 40


class FakeBrowserd:
    def __init__(self):
        self.calls, self.ready, self.fail_start = [], True, False

    def start(self, sid, url, hosts):
        self.calls.append(("start", sid, url, tuple(hosts)))
        if self.fail_start:
            raise ob.BrowserError("browserd 500")
        return {}

    def status(self, sid):
        return {"ready": self.ready}

    def start_worker(self, sid, task_id, token):
        assert ob.worker_token_ok(task_id, token)
        self.calls.append(("worker", sid, task_id))
        return {}

    def stop_worker(self, sid):
        self.calls.append(("stop_worker", sid))
        return {}

    def stop(self, sid):
        self.calls.append(("stop", sid))
        return {}


@pytest.fixture
def srv(env, monkeypatch):
    client, hdr, ids, db, *_ = env
    st = get_ops_settings()
    monkeypatch.setattr(st, "ops_browser_enabled", True)
    monkeypatch.setattr(st, "ops_browserd_token", SecretStr(BTOKEN))
    monkeypatch.setattr(st, "ops_browser_max_sessions", 1)
    fake = FakeBrowserd()
    monkeypatch.setattr(ob, "BrowserdClient", lambda *a, **k: fake)
    for slug in ("alfa", "beta"):
        c = db.query(OpsCompany).filter_by(slug=slug).one()
        c.onec_url, c.onec_login, c.run_on = URL.replace("240940000090", slug), "agent", "server"
    db.commit()
    _open(client, hdr, "bank-align")
    return client, hdr, ids, db, fake


def _create(client, hdr, cid, who="staff"):
    return client.post(f"/api/ops/companies/{cid}/tasks", headers=hdr[who],
                       json={"skill_slug": "bank-align", "inputs": {"period": "2026-01-01..2026-03-31"}})


def test_full_server_chain(srv, monkeypatch):
    client, hdr, ids, db, fake = srv
    t = _create(client, hdr, ids["alfa"]).json()["task"]
    assert (t["status"], t["run_on"]) == ("awaiting_login", "server")
    assert fake.calls[0][0] == "start" and fake.calls[0][3] == ("host1c.kz",)
    # слушатель этапа 1 этого задания не видит
    assert client.get("/api/ops/agent/login-wait", headers=AGENT).json()["items"] == []
    assert client.get("/api/ops/agent/tasks", headers=AGENT).json()["items"] == []
    # баннер: браузер готов → экран с вводом; у агента соединения нет (воркер не запускался)
    b = client.get("/api/ops/my/banners", headers=hdr["staff"]).json()["items"][0]
    assert b["browser"]["state"] == "awaiting_login" and b["tab_opened_at"]
    v = client.get(f"/api/ops/tasks/{t['id']}/viewer", headers=hdr["staff"]).json()
    assert v["mode"] == "input" and "/browser/s/" in v["url"] and "?t=" in v["url"]
    assert client.get(f"/api/ops/tasks/{t['id']}/viewer", headers=hdr["staff2"]).status_code == 404
    assert not any(c[0] == "worker" for c in fake.calls)
    # «Готово» → воркер
    client.post(f"/api/ops/tasks/{t['id']}/login-done", headers=hdr["staff"])
    assert ("worker", 1, t["id"]) in fake.calls
    W = {"X-Ops-Worker-Token": ob.worker_token(t["id"])}
    assert client.get(f"/api/ops/worker/tasks/{t['id']}", headers={"X-Ops-Worker-Token": "x" * 64}).status_code == 404
    assert client.get(f"/api/ops/worker/tasks/{t['id']}", headers=AGENT).status_code == 404
    r = client.post(f"/api/ops/worker/tasks/{t['id']}/status", headers=W, json={"status": "running"})
    assert r.status_code == 200, r.text
    assert r.json()["task"]["status"] == "running"
    assert client.get(f"/api/ops/tasks/{t['id']}/viewer", headers=hdr["staff"]).json()["mode"] == "watch"
    # «Забрать управление» → экран с вводом, воркер видит control=human
    assert client.post(f"/api/ops/tasks/{t['id']}/control", headers=hdr["staff"], json={"control": "human"}).status_code == 200
    assert client.get(f"/api/ops/worker/tasks/{t['id']}", headers=W).json()["control"] == "human"
    assert client.get(f"/api/ops/tasks/{t['id']}/viewer", headers=hdr["staff"]).json()["mode"] == "input"
    client.post(f"/api/ops/tasks/{t['id']}/control", headers=hdr["staff"], json={"control": "agent"})
    # итог → контейнер удалён, сайт подтягивает журнал прогона из main (фоном, после ответа)
    import app.operations.router as ops_router
    refreshed = []
    monkeypatch.setattr(ops_router, "_refresh_after_worker", lambda: refreshed.append(1))
    r = client.post(f"/api/ops/worker/tasks/{t['id']}/result", headers=W, json={"status": "done", "result_summary": "ок"})
    assert r.json()["task"]["status"] == "done"
    s = db.query(OpsBrowserSession).one()
    db.refresh(s)
    assert s.state == "destroyed" and ("stop", s.id) in fake.calls
    assert refreshed == [1]


def test_login_lost_disconnects_worker(srv):
    client, hdr, ids, db, fake = srv
    tid = _create(client, hdr, ids["alfa"]).json()["task"]["id"]
    client.get("/api/ops/my/banners", headers=hdr["staff"])
    client.post(f"/api/ops/tasks/{tid}/login-done", headers=hdr["staff"])
    W = {"X-Ops-Worker-Token": ob.worker_token(tid)}
    client.post(f"/api/ops/worker/tasks/{tid}/status", headers=W, json={"status": "running"})
    r = client.post(f"/api/ops/worker/tasks/{tid}/status", headers=W, json={"status": "awaiting_login", "note": "сессия 1С истекла"})
    assert r.json()["task"]["status"] == "awaiting_login"
    assert db.query(OpsBrowserSession).one().state == "awaiting_login"
    assert ("stop_worker", 1) in fake.calls


def test_limits_and_expiry(srv, monkeypatch):
    client, hdr, ids, db, fake = srv
    a = _create(client, hdr, ids["alfa"]).json()["task"]
    b = _create(client, hdr, ids["beta"], who="owner").json()["task"]      # одна сессия на сервер — вторая ждёт
    client.get("/api/ops/my/banners", headers=hdr["owner"])
    db.expire_all()
    assert db.get(OpsTask, b["id"]).status_note == "ждём свободный серверный браузер"
    # простой 10 минут → истекло, контейнер удалён, место освобождается
    s = db.query(OpsBrowserSession).filter_by(task_id=a["id"]).one()
    s.last_activity_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=11)
    db.commit()
    client.get("/api/ops/my/banners", headers=hdr["owner"])
    db.expire_all()
    assert db.get(OpsTask, a["id"]).status == "expired"
    assert db.query(OpsBrowserSession).filter_by(task_id=a["id"]).one().state == "destroyed"
    assert db.query(OpsBrowserSession).filter_by(task_id=b["id"]).one().state in ("browser_starting", "awaiting_login")
    # лимит запусков сотрудника в сутки
    monkeypatch.setattr(get_ops_settings(), "ops_staff_runs_per_day", 1)
    c = db.query(OpsCompany).filter_by(slug="alfa").one()
    t = _create(client, hdr, ids["alfa"]).json()["task"]
    assert t["status"] == "failed" and "лимит" in t["error"]


def test_browser_start_failure(srv):
    client, hdr, ids, db, fake = srv
    fake.fail_start = True
    t = _create(client, hdr, ids["alfa"]).json()["task"]
    assert t["status"] == "failed" and "браузер не запустился" in t["error"]


def test_disabled_or_eds_stays_stage1(env, monkeypatch):
    client, hdr, ids, db, *_ = env
    c = db.query(OpsCompany).filter_by(slug="alfa").one()
    c.onec_url, c.run_on = URL, "server"
    db.commit()
    t = client.post(f"/api/ops/companies/{ids['alfa']}/tasks", headers=hdr["owner"],
                    json={"skill_slug": "bank-align", "inputs": {"period": "2026-01"}}).json()["task"]
    assert t["run_on"] == "manual"            # флаг выключен — этап 1
    from app.operations.models import OpsSkill
    sk = OpsSkill(slug="x", needs=["1c", "knp"], manifest_json={})
    assert ob.auth_mode(sk) == "local_chrome"
    sk.manifest_json = {"auth_mode": "server_browser"}
    assert ob.auth_mode(sk) == "server_browser"


def test_pilot_only_listed_companies(srv, monkeypatch):
    """OPS_BROWSER_ONLY: при включённом флаге в серверный браузер идут только перечисленные компании."""
    _client, _hdr, _ids, db, *_ = srv
    c = db.query(OpsCompany).filter_by(slug="alfa").one()
    c.onec_url, c.run_on = URL, "server"
    db.commit()
    from app.operations.models import OpsSkill
    sk = OpsSkill(slug="x", needs=["1c"], manifest_json={})
    monkeypatch.setattr(get_ops_settings(), "ops_browser_only", "toptechpolymer, other")
    assert ob.runs_on_server(c, sk) is False
    monkeypatch.setattr(get_ops_settings(), "ops_browser_only", "other,alfa")
    assert ob.runs_on_server(c, sk) is True
    monkeypatch.setattr(get_ops_settings(), "ops_browser_only", "")
    assert ob.runs_on_server(c, sk) is True


def test_staff_on_server_everywhere(srv, monkeypatch):
    """OPS_BROWSER_STAFF: сотрудник — серверный браузер по всем компаниям «на сервере»; администратор — по фильтру."""
    _client, _hdr, _ids, db, *_ = srv
    c = db.query(OpsCompany).filter_by(slug="alfa").one()
    c.onec_url, c.run_on = URL, "server"
    db.commit()
    from app.operations.models import OpsSkill
    sk = OpsSkill(slug="x", needs=["1c"], manifest_json={})
    eds = OpsSkill(slug="y", needs=["1c", "knp"], manifest_json={})
    monkeypatch.setattr(get_ops_settings(), "ops_browser_only", "toptechpolymer")
    monkeypatch.setattr(get_ops_settings(), "ops_browser_staff", False)
    assert ob.runs_on_server(c, sk, staff=True) is False
    monkeypatch.setattr(get_ops_settings(), "ops_browser_staff", True)
    assert ob.runs_on_server(c, sk, staff=True) is True
    assert ob.runs_on_server(c, sk, staff=False) is False      # администратор — ноутбук
    assert ob.runs_on_server(c, eds, staff=True) is False      # ЭЦП — только ноутбук
    monkeypatch.setattr(get_ops_settings(), "ops_browser_skip_hosts", "host1c.kz")
    c.onec_url = "https://host1c.kz/123_vc05_bk"
    assert ob.runs_on_server(c, sk, staff=True) is False       # хостинг не пускает сервер — ноутбук
    c.onec_url = "https://c01.host1c.kz/123_BUH"
    assert ob.runs_on_server(c, sk, staff=True) is True        # совпадение хоста точное
    c.run_on = None
    assert ob.runs_on_server(c, sk, staff=True) is False       # «Запуск» не на сервере

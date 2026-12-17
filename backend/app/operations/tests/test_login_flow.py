"""Вход в 1С человеком, этап 1 (allkey-ops docs/tz-ops-browser-sessions.md, владелец 17.12.2026).

Цепочка: задание скилла с needs: 1c → awaiting_login (агенту не видно) → «Готово» → login_done → агент берёт →
вход не обнаружен → снова awaiting_login | running → done. Отмена, 15 минут ожидания, одна операция на базу.
"""
import datetime as dt

from app.operations import tasks as ot
from app.operations.models import OpsCompany, OpsTask
from app.operations.tests.test_ops_tasks import AGENT, _open, env  # noqa: F401  (фикстура)

URL = "https://host1c.kz/240940000090_vc05_bk/ru_RU/"


def _setup(db, ids):
    for slug in ("alfa", "beta"):
        c = db.query(OpsCompany).filter_by(slug=slug).one()
        c.onec_url, c.onec_login = URL, "agent"
    db.commit()


def _create(client, hdr, cid, who="owner", period="2026-01-01..2026-12-16"):
    return client.post(f"/api/ops/companies/{cid}/tasks", headers=hdr[who],
                       json={"skill_slug": "bank-align", "inputs": {"period": period}})


def _agent_ids(client):
    return [t["id"] for t in client.get("/api/ops/agent/tasks", headers=AGENT).json()["items"]]


def test_base_key():
    assert ot.onec_base_key(URL) == "host1c.kz/240940000090_vc05_bk"
    assert ot.onec_base_key("https://HOST1C.kz/240940000090_vc05_bk") == "host1c.kz/240940000090_vc05_bk"
    assert ot.onec_base_key("https://buh.uchet.kz/a/b/ru_RU/x") == "buh.uchet.kz/a/b"
    assert ot.onec_base_key("") is None and ot.onec_base_key(None) is None


def test_full_chain(env):
    client, hdr, ids, db, *_ = env
    _setup(db, ids)
    r = _create(client, hdr, ids["alfa"])
    assert r.status_code == 200, r.text
    t = r.json()["task"]
    assert (t["status"], t["login_flow"]) == ("awaiting_login", True) and t["login_deadline"]
    tid = t["id"]
    # пока человек не нажал «Готово», агенту задания нет — он не открывает и не читает страницу 1С
    assert tid not in _agent_ids(client)
    assert client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT).status_code == 409
    # баннер автора: логин агента для подсказки и адрес базы; пароля нет нигде
    b = client.get("/api/ops/my/banners", headers=hdr["owner"]).json()["items"]
    assert [(x["id"], x["status"], x["onec_login"], x["onec_url"]) for x in b] == [(tid, "awaiting_login", "agent", URL)]
    assert not any("pass" in k for k in b[0])
    assert client.get("/api/ops/my/banners", headers=hdr["staff"]).json()["items"] == []
    # «Готово» → login_done → агент берёт
    assert client.post(f"/api/ops/tasks/{tid}/login-done", headers=hdr["owner"]).json()["task"]["status"] == "login_done"
    assert tid in _agent_ids(client)
    assert client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT).status_code == 200
    # вход не обнаружен → снова ждёт входа, агенту не видно
    r = client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT,
                    json={"status": "awaiting_login", "note": "вход не обнаружен"}).json()["task"]
    assert (r["status"], r["status_note"], r["taken_by"]) == ("awaiting_login", "вход не обнаружен", None)
    assert tid not in _agent_ids(client)
    # второй раз — вход есть: running → [стоп] → «Подтвердить» → done
    client.post(f"/api/ops/tasks/{tid}/login-done", headers=hdr["owner"])
    client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT)
    assert client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT, json={"status": "running"}).status_code == 200
    client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT, json={"status": "waiting_approval", "note": "план"})
    assert client.get(f"/api/ops/agent/tasks/{tid}", headers=AGENT).json()["approved_at"] is None
    assert client.post(f"/api/ops/tasks/{tid}/approve", headers=hdr["staff"]).status_code == 403   # не автор
    assert client.post(f"/api/ops/tasks/{tid}/approve", headers=hdr["owner"]).status_code == 200
    assert client.get(f"/api/ops/agent/tasks/{tid}", headers=AGENT).json()["approved_by"] == "owner@t.kz"
    client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT, json={"status": "running"})
    r = client.post(f"/api/ops/agent/tasks/{tid}/result", headers=AGENT,
                    json={"status": "done", "result_summary": "период 01.01–16.12.2026, черновики: 3"})
    assert r.json()["task"]["status"] == "done"
    # итог на баннере, пока не закрыли
    assert [x["status"] for x in client.get("/api/ops/my/banners", headers=hdr["owner"]).json()["items"]] == ["done"]
    assert client.post(f"/api/ops/tasks/{tid}/dismiss-banner", headers=hdr["owner"]).status_code == 200
    assert client.get("/api/ops/my/banners", headers=hdr["owner"]).json()["items"] == []


def test_new_stop_needs_new_approval(env):
    client, hdr, ids, db, *_ = env
    _setup(db, ids)
    tid = _create(client, hdr, ids["alfa"]).json()["task"]["id"]
    client.post(f"/api/ops/tasks/{tid}/login-done", headers=hdr["owner"])
    client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT)
    client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT, json={"status": "waiting_approval"})
    client.post(f"/api/ops/tasks/{tid}/approve", headers=hdr["owner"])
    client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT, json={"status": "running"})
    client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT, json={"status": "waiting_approval"})
    assert client.get(f"/api/ops/agent/tasks/{tid}", headers=AGENT).json()["approved_at"] is None


def test_cancel_before_agent(env):
    client, hdr, ids, db, *_ = env
    _setup(db, ids)
    tid = _create(client, hdr, ids["alfa"]).json()["task"]["id"]
    assert client.post(f"/api/ops/tasks/{tid}/cancel", headers=hdr["owner"]).json()["task"]["status"] == "cancelled"
    assert client.post(f"/api/ops/tasks/{tid}/login-done", headers=hdr["owner"]).status_code == 409
    assert tid not in _agent_ids(client)


def test_expired_after_15_minutes(env):
    client, hdr, ids, db, *_ = env
    _setup(db, ids)
    tid = _create(client, hdr, ids["alfa"]).json()["task"]["id"]
    t = db.get(OpsTask, tid)
    t.login_deadline = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)
    db.commit()
    r = client.post(f"/api/ops/tasks/{tid}/login-done", headers=hdr["owner"])
    assert r.status_code == 409 and "истекло" in r.json()["detail"]
    b = client.get("/api/ops/my/banners", headers=hdr["owner"]).json()["items"]
    assert [x["status"] for x in b] == ["expired"]
    # истёкшее не держит ни базу, ни «одно незавершённое задание скилла»
    assert _create(client, hdr, ids["alfa"]).json()["task"]["status"] == "awaiting_login"


def test_one_operation_per_base(env):
    client, hdr, ids, db, *_ = env
    _setup(db, ids)        # alfa и beta — одна и та же база (для теста)
    first = _create(client, hdr, ids["alfa"]).json()["task"]["id"]
    second = _create(client, hdr, ids["beta"]).json()["task"]
    assert second["status"] == "queued" and f"#{first}" in second["status_note"]
    assert second["id"] not in _agent_ids(client)
    b = client.get("/api/ops/my/banners", headers=hdr["owner"]).json()["items"]
    assert [(x["id"], x["base_busy_by"]) for x in b] == [(first, None), (second["id"], first)]
    # «Готово» на ждущей в очереди — нельзя
    assert client.post(f"/api/ops/tasks/{second['id']}/login-done", headers=hdr["owner"]).status_code == 409
    # повторный клик по той же компании и скиллу — 409, как и раньше
    assert _create(client, hdr, ids["alfa"]).status_code == 409
    # первая закончилась → вторая ждёт входа
    client.post(f"/api/ops/tasks/{first}/login-done", headers=hdr["owner"])
    client.post(f"/api/ops/agent/tasks/{first}/take", headers=AGENT)
    client.post(f"/api/ops/agent/tasks/{first}/result", headers=AGENT, json={"status": "failed", "error": "x"})
    st = client.get(f"/api/ops/tasks/{second['id']}", headers=hdr["owner"]).json()
    assert st["status"] == "queued"     # tick ленивый: сработает на чтении очереди/баннера
    client.get("/api/ops/my/banners", headers=hdr["owner"])
    assert client.get(f"/api/ops/tasks/{second['id']}", headers=hdr["owner"]).json()["status"] == "awaiting_login"


def test_staff_own_tasks_only(env):
    client, hdr, ids, db, *_ = env
    _setup(db, ids)
    _open(client, hdr, "bank-align")
    t = _create(client, hdr, ids["alfa"], who="staff").json()["task"]
    assert t["status"] == "awaiting_login"
    assert client.post(f"/api/ops/tasks/{t['id']}/login-done", headers=hdr["staff2"]).status_code == 403
    assert [x["id"] for x in client.get("/api/ops/my/banners", headers=hdr["staff"]).json()["items"]] == [t["id"]]
    assert client.get("/api/ops/my/banners", headers=hdr["staff2"]).json()["items"] == []
    for who in ("client", "anon"):
        assert client.get("/api/ops/my/banners", headers=hdr[who]).status_code in (401, 404)
    assert client.post(f"/api/ops/tasks/{t['id']}/login-done", headers=hdr["staff"]).status_code == 200
    # «Готово» нажато, агент ещё не взял — автор может отменить; взятое не отменяет никто (как раньше)
    client.post(f"/api/ops/agent/tasks/{t['id']}/take", headers=AGENT)
    assert client.post(f"/api/ops/tasks/{t['id']}/cancel", headers=hdr["staff"]).status_code == 409
    assert client.post(f"/api/ops/tasks/{t['id']}/cancel", headers=hdr["owner"]).status_code == 409


def test_without_onec_url_old_flow(env):
    client, hdr, ids, db, *_ = env
    t = _create(client, hdr, ids["alfa"]).json()["task"]     # адреса базы нет → прежняя очередь
    assert (t["status"], t["login_flow"]) == ("queued", False)
    assert t["id"] in _agent_ids(client)


def test_listener_opens_tab(env):
    client, hdr, ids, db, *_ = env
    _setup(db, ids)
    tid = _create(client, hdr, ids["alfa"]).json()["task"]["id"]
    w = client.get("/api/ops/agent/login-wait", headers=AGENT).json()["items"]
    assert w == [{"id": tid, "slug": "alfa", "skill_slug": "bank-align", "onec_url": URL, "tab_opened_at": None}]
    assert client.get("/api/ops/agent/login-wait", headers=hdr["owner"]).status_code == 404
    r = client.post(f"/api/ops/agent/tasks/{tid}/tab-opened", headers=AGENT).json()["task"]
    assert r["tab_opened_at"] and r["status"] == "awaiting_login"
    b = client.get("/api/ops/my/banners", headers=hdr["owner"]).json()["items"][0]
    assert b["tab_opened_at"]
    client.post(f"/api/ops/tasks/{tid}/login-done", headers=hdr["owner"])
    assert client.get("/api/ops/agent/login-wait", headers=AGENT).json()["items"] == []
    assert client.post(f"/api/ops/agent/tasks/{tid}/tab-opened", headers=AGENT).status_code == 409

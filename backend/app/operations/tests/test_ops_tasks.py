"""B-lite.1 — скиллы (ops_skills) и задания (ops_tasks), владелец 11.12.2026 (allkey-ops docs/tz-operations-b-lite.md)."""
import datetime as dt

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.auth.jwt import create_access_token
from app.database import Base, get_db
import app.users.models  # noqa: F401
from app.users.models import User
from app.operations import access, cli
from app.operations import tasks as ot
from app.operations.access import OpsGateMiddleware
from app.operations.config import get_ops_settings
from app.operations.models import OpsCompany, OpsSkill, OpsTask, UserRoleAssignment
from app.operations.router import ext_router, router
from app.operations.skills import applies_failures, sync_skills

TOKEN = "t" * 40
AGENT = {"X-Ops-Agent-Token": TOKEN}

BANK_ALIGN = """name: bank-align
title: Выравнивание выписки
version: 0.1.0
status: dev
needs: [1c, drive, allkey]
tools: [allkey.bank-reconcile]
inputs:
  - name: period
    type: date-range
    required: true
    label: Период
  - name: accounts
    type: text
    required: false
applies_when: {}
mode: plan
depends_on: []
"""
GPH = """name: gph-accrual
title: ГПХ
version: 0.1.0
status: dev
needs: [1c]
inputs:
  - name: period
    type: month
    required: true
applies_when: { has_gph: true }
mode: plan
depends_on: [bank-align]
"""
FNO = """name: fno-100
title: ФНО 100
version: 0.1.0
status: dev
inputs: []
applies_when:
  tax.regime: general
mode: plan
"""
KGD = """name: kgd-public-check
title: КГД
version: 0.2.0
status: dev
inputs: []
applies_when: {}
mode: execute
"""


def make_repo(tmp_path, extra=None):
    skills = {"bank-align": BANK_ALIGN, "gph-accrual": GPH, "fno-100": FNO, "kgd-public-check": KGD,
              "_template": "name: skill-slug\nmode: plan\n"}
    skills.update(extra or {})
    for slug, text in skills.items():
        d = tmp_path / "skills" / slug
        d.mkdir(parents=True, exist_ok=True)
        (d / "manifest.yaml").write_text(text, encoding="utf-8")
    return tmp_path


@pytest.fixture
def env(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    users = {
        "owner": User(email="owner@t.kz", hashed_password="x", full_name="В", role="admin", is_active=True),
        "staff": User(email="staff@t.kz", hashed_password="x", full_name="С", role="employee", is_active=True),
        "staff2": User(email="staff2@t.kz", hashed_password="x", full_name="С2", role="employee", is_active=True),
        "client": User(email="client@t.kz", hashed_password="x", full_name="П", role="client", is_active=True),
    }
    db.add_all(users.values())
    db.commit()
    db.add(UserRoleAssignment(user_id=users["owner"].id, role="admin"))
    db.add(UserRoleAssignment(user_id=users["staff"].id, role="staff"))
    db.add(UserRoleAssignment(user_id=users["staff2"].id, role="staff"))
    comps = {
        "alfa": OpsCompany(slug="alfa", name="Альфа ТОО", bin="111111111111", active=True,
                           card_json={"id": "alfa", "tax": {"regime": "general", "features": {"has_gph": True}}}),
        "beta": OpsCompany(slug="beta", name="Бета ТОО", bin="222222222222", active=True,
                           card_json={"id": "beta", "tax": {"regime": "simplified", "features": {"has_gph": False}}}),
        "secret": OpsCompany(slug="secret", name="Скрытая ТОО", active=True, hidden=True, card_json={"id": "secret"}),
        "old": OpsCompany(slug="old", name="Архив ТОО", active=False, card_json={"id": "old"}),
    }
    db.add_all(comps.values())
    db.commit()

    monkeypatch.setattr(get_ops_settings(), "arty_ops_path", str(make_repo(tmp_path)))
    monkeypatch.setattr(get_ops_settings(), "ops_agent_token", SecretStr(TOKEN))
    assert sync_skills(db).created == 4

    app = FastAPI()
    app.add_middleware(OpsGateMiddleware, session_factory=Session)
    app.include_router(ext_router)
    app.include_router(router)

    def _get_db():
        x = Session()
        try:
            yield x
        finally:
            x.close()

    app.dependency_overrides[get_db] = _get_db
    monkeypatch.setattr(access, "SessionLocal", Session)
    client = TestClient(app, raise_server_exceptions=False)
    hdr = {k: {"Authorization": "Bearer " + create_access_token({"sub": u.email})} for k, u in users.items()}
    hdr["anon"] = {}
    ids = {c.slug: c.id for c in comps.values()}
    yield client, hdr, ids, db, Session, tmp_path
    db.close()


def _open(client, hdr, slug):
    return client.post(f"/api/ops/skills/{slug}/staff-enabled", headers=hdr["owner"], json={"enabled": True})


# --- синхронизация скиллов -------------------------------------------------------------------------

def test_sync_skips_template_keeps_staff_switch_marks_missing(env):
    client, hdr, _, db, _, tmp_path = env
    slugs = sorted(s.slug for s in db.query(OpsSkill))
    assert slugs == ["bank-align", "fno-100", "gph-accrual", "kgd-public-check"]  # без _template
    ba = db.query(OpsSkill).filter_by(slug="bank-align").one()
    assert (ba.mode_default, ba.needs, ba.enabled_for_staff, ba.status) == ("plan", ["1c", "drive", "allkey"], False, "dev")
    assert _open(client, hdr, "bank-align").status_code == 200
    # манифест изменился, скилл пропал — переключатель не сбрасывается, пропавший помечается, не удаляется
    (tmp_path / "skills" / "bank-align" / "manifest.yaml").write_text(BANK_ALIGN.replace("0.1.0", "0.2.0"), encoding="utf-8")
    import shutil
    shutil.rmtree(tmp_path / "skills" / "fno-100")
    r = client.post("/api/ops/skills/sync", headers=hdr["owner"]).json()
    assert (r["ok"], r["updated"], r["unchanged"], r["missing_in_repo"]) == (True, 1, 2, 1)
    db.expire_all()
    ba = db.query(OpsSkill).filter_by(slug="bank-align").one()
    assert ba.version == "0.2.0" and ba.enabled_for_staff is True
    assert db.query(OpsSkill).filter_by(slug="fno-100").one().missing_in_repo is True
    for who in ("staff", "client", "anon"):
        assert client.post("/api/ops/skills/sync", headers=hdr[who]).status_code == 404
        assert client.post("/api/ops/skills/bank-align/staff-enabled", headers=hdr[who],
                           json={"enabled": False}).status_code == 404


def test_cli_sync_includes_skills(env, monkeypatch, capsys):
    _, _, _, db, Session, tmp_path = env
    monkeypatch.setattr(cli, "SessionLocal", Session)
    monkeypatch.setattr(cli.Base.metadata, "create_all", lambda **k: None)
    monkeypatch.setattr(cli, "ensure_ops_schema", lambda e: [])
    (tmp_path / "clients").mkdir()
    assert cli.main(["sync", "--skip-validator"]) == 0
    out = capsys.readouterr().out
    assert "Скиллы: всего 4; новых 0, изменено 0, без изменений 4" in out


def test_applies_when_paths():
    card = {"tax": {"regime": "general", "features": {"has_gph": True, "has_import": False}}}
    assert applies_failures({}, card) == []
    assert applies_failures({"has_gph": True}, card) == []            # ключ без точки → tax.features
    assert applies_failures({"tax.regime": "general"}, card) == []     # путь от корня
    assert applies_failures({"has_import": True}, card) == ["has_import: нужно True"]
    assert applies_failures({"is_forwarder": True}, card) == ["is_forwarder: в карточке нет"]
    assert applies_failures({"tax.regime": ["general", "simplified"]}, card) == []


def test_skills_list_admin_all_staff_enabled_and_applicable(env):
    client, hdr, ids, *_ = env
    names = lambda r: [s["slug"] for s in r.json()["items"]]  # noqa: E731
    assert names(client.get("/api/ops/skills", headers=hdr["owner"])) == ["bank-align", "fno-100", "gph-accrual",
                                                                          "kgd-public-check"]
    assert names(client.get("/api/ops/skills", headers=hdr["staff"])) == []          # закрыто по умолчанию
    for s in ("bank-align", "gph-accrual", "kgd-public-check"):
        _open(client, hdr, s)
    assert names(client.get("/api/ops/skills", headers=hdr["staff"])) == ["bank-align", "gph-accrual", "kgd-public-check"]
    # по компании — только применимые
    assert names(client.get(f"/api/ops/skills?company_id={ids['beta']}", headers=hdr["staff"])) == ["bank-align",
                                                                                                    "kgd-public-check"]
    assert names(client.get(f"/api/ops/skills?company_id={ids['alfa']}", headers=hdr["owner"])) == [
        "bank-align", "fno-100", "gph-accrual", "kgd-public-check"]
    staff_items = client.get("/api/ops/skills", headers=hdr["staff"]).json()["items"]
    assert "manifest_json" not in staff_items[0]
    assert {s["slug"]: s["mode_max"] for s in staff_items}["kgd-public-check"] == "plan"
    assert client.get(f"/api/ops/skills?company_id={ids['secret']}", headers=hdr["staff"]).status_code == 404
    for who in ("client", "anon"):
        assert client.get("/api/ops/skills", headers=hdr[who]).status_code == 404


# --- создание задания: серверные проверки ----------------------------------------------------------

def test_create_task_admin_checks(env):
    client, hdr, ids, db, *_ = env
    url = f"/api/ops/companies/{ids['alfa']}/tasks"
    r = client.post(url, headers=hdr["owner"], json={"skill_slug": "bank-align", "inputs": {"period": "2026-11"},
                                                     "text": "сверить ноябрь"})
    assert r.status_code == 200, r.text
    t = r.json()["task"]
    assert (t["status"], t["mode"], t["created_by"], t["source"], t["run_on"], t["inputs"]) == (
        "queued", "plan", "owner@t.kz", "manual", "manual", {"period": "2026-11"})
    assert r.json()["warnings"] == []
    # второй незавершённый по той же компании и скиллу — 409
    assert client.post(url, headers=hdr["owner"], json={"skill_slug": "bank-align",
                                                        "inputs": {"period": "2026-10"}}).status_code == 409
    # обязательный инпут, лишний инпут, неизвестный скилл, режим, длина текста
    assert client.post(url, headers=hdr["owner"], json={"skill_slug": "gph-accrual"}).status_code == 400
    assert client.post(url, headers=hdr["owner"], json={"skill_slug": "fno-100", "inputs": {"x": 1}}).status_code == 400
    assert client.post(url, headers=hdr["owner"], json={"skill_slug": "nope"}).status_code == 404
    assert client.post(url, headers=hdr["owner"], json={"skill_slug": "fno-100", "mode": "run"}).status_code == 400
    assert client.post(url, headers=hdr["owner"], json={"skill_slug": "fno-100", "text": "я" * 2001}).status_code == 400
    # admin может execute; depends_on — предупреждение, не запрет
    r = client.post(url, headers=hdr["owner"], json={"skill_slug": "gph-accrual", "inputs": {"period": "2026-11"},
                                                     "mode": "execute"})
    assert r.status_code == 200 and r.json()["task"]["mode"] == "execute"
    assert "bank-align" in r.json()["warnings"][0]
    # архивная компания — 400; скрытая для admin доступна
    assert client.post(f"/api/ops/companies/{ids['old']}/tasks", headers=hdr["owner"],
                       json={"skill_slug": "fno-100"}).status_code == 400


def test_create_task_applies_when(env):
    client, hdr, ids, *_ = env
    r = client.post(f"/api/ops/companies/{ids['beta']}/tasks", headers=hdr["owner"],
                    json={"skill_slug": "gph-accrual", "inputs": {"period": "2026-11"}})
    assert r.status_code == 400 and "has_gph" in r.json()["detail"]
    r = client.post(f"/api/ops/companies/{ids['beta']}/tasks", headers=hdr["owner"], json={"skill_slug": "fno-100"})
    assert r.status_code == 400 and "tax.regime" in r.json()["detail"]
    assert "simplified" not in r.json()["detail"]   # значения карточки в ответ не попадают


def test_staff_restrictions(env):
    client, hdr, ids, db, *_ = env
    url = f"/api/ops/companies/{ids['alfa']}/tasks"
    body = {"skill_slug": "bank-align", "inputs": {"period": "2026-11"}}
    # скилл не открыт сотрудникам — для него его нет
    assert client.post(url, headers=hdr["staff"], json=body).status_code == 404
    _open(client, hdr, "bank-align")
    _open(client, hdr, "kgd-public-check")
    # execute запрещён; выше режима манифеста — запрещено
    assert client.post(url, headers=hdr["staff"], json=body | {"mode": "execute"}).status_code == 403
    assert client.post(url, headers=hdr["staff"], json={"skill_slug": "kgd-public-check", "mode": "execute"}).status_code == 403
    r = client.post(url, headers=hdr["staff"], json=body | {"mode": "check"})
    assert r.status_code == 200 and r.json()["task"]["mode"] == "check"
    tid = r.json()["task"]["id"]
    # скрытая компания — 404, архивная — 400
    assert client.post(f"/api/ops/companies/{ids['secret']}/tasks", headers=hdr["staff"], json=body).status_code == 404
    # client/anon — 404 на всё
    for who in ("client", "anon"):
        assert client.post(url, headers=hdr[who], json=body).status_code == 404
        assert client.get(url, headers=hdr[who]).status_code == 404
        assert client.get(f"/api/ops/tasks/{tid}", headers=hdr[who]).status_code == 404
    # сотрудник видит задания компании, но без стоимости и ссылки на журнал
    items = client.get(url, headers=hdr["staff"]).json()["items"]
    assert [i["id"] for i in items] == [tid] and "cost_usd" not in items[0] and "journal_ref" not in items[0]
    assert "cost_usd" in client.get(f"/api/ops/tasks/{tid}", headers=hdr["owner"]).json()
    # отменить: чужой сотрудник — 403, автор — 200, повторно — 409
    assert client.post(f"/api/ops/tasks/{tid}/cancel", headers=hdr["staff2"]).status_code == 403
    assert client.post(f"/api/ops/tasks/{tid}/cancel", headers=hdr["staff"]).status_code == 200
    assert client.post(f"/api/ops/tasks/{tid}/cancel", headers=hdr["staff"]).status_code == 409
    # задание скрытой компании сотруднику не видно
    sid = client.post(f"/api/ops/companies/{ids['secret']}/tasks", headers=hdr["owner"],
                      json={"skill_slug": "kgd-public-check"}).json()["task"]["id"]
    assert client.get(f"/api/ops/tasks/{sid}", headers=hdr["staff"]).status_code == 404
    assert client.get(f"/api/ops/companies/{ids['secret']}/tasks", headers=hdr["staff"]).status_code == 404


# --- агент: take / status / result / TTL ------------------------------------------------------------

def test_agent_take_409_status_result(env):
    client, hdr, ids, db, *_ = env
    tid = client.post(f"/api/ops/companies/{ids['alfa']}/tasks", headers=hdr["owner"],
                      json={"skill_slug": "bank-align", "inputs": {"period": "2026-11"}}).json()["task"]["id"]
    items = client.get("/api/ops/agent/tasks", headers=AGENT).json()["items"]
    assert [(i["id"], i["slug"], i["bin"], i["skill_slug"]) for i in items] == [(tid, "alfa", "111111111111", "bank-align")]
    # маршруты агента — только по токену
    for bad in ({}, {"X-Ops-Agent-Token": "x" * 40}, hdr["owner"], hdr["staff"]):
        assert client.get("/api/ops/agent/tasks", headers=bad).status_code == 404
        assert client.post(f"/api/ops/agent/tasks/{tid}/take", headers=bad).status_code == 404
    t = client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT, json={})
    assert t.status_code == 200 and t.json()["task"]["status"] == "taken" and t.json()["task"]["taken_by"]
    assert client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT, json={}).status_code == 409
    assert client.get("/api/ops/agent/tasks", headers=AGENT).json()["items"] == []    # взятое не отдаётся
    # отменить взятое нельзя
    assert client.post(f"/api/ops/tasks/{tid}/cancel", headers=hdr["owner"]).status_code == 409
    s = client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT, json={"status": "running"})
    assert s.status_code == 200 and s.json()["task"]["started_at"]
    s = client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT,
                    json={"status": "waiting_approval", "note": "план в чате"})
    assert s.json()["task"]["status"] == "waiting_approval"
    assert client.get(f"/api/ops/tasks/{tid}", headers=hdr["owner"]).json()["status_note"] == "план в чате"
    assert client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT, json={"status": "done"}).status_code == 400
    r = client.post(f"/api/ops/agent/tasks/{tid}/result", headers=AGENT, json={
        "status": "done", "result_summary": "3 платёжки поправлены", "journal_ref": "_agent/alfa/runs/2026-12-11_bank-align.md",
        "docs_created": [], "tokens_in": 120000, "tokens_out": 8000, "cost_usd": 1.25, "plan_edits": 1})
    # ответ — JSON с task_dict (слушатель читает его как есть)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    rt = r.json()
    assert rt["ok"] is True and rt["task"]["id"] == tid and rt["task"]["status"] == "done"
    assert (rt["task"]["slug"], rt["task"]["result_summary"], rt["task"]["cost_usd"]) == ("alfa", "3 платёжки поправлены", 1.25)
    d = client.get(f"/api/ops/tasks/{tid}", headers=hdr["owner"]).json()
    assert (d["status"], d["cost_usd"], d["plan_edits"], d["finished_at"] is not None) == ("done", 1.25, 1, True)
    assert client.post(f"/api/ops/agent/tasks/{tid}/result", headers=AGENT, json={"status": "done"}).status_code == 409
    assert client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT).status_code == 409   # закрыто
    # закрытое не мешает новому заданию того же скилла (история остаётся)
    assert client.post(f"/api/ops/companies/{ids['alfa']}/tasks", headers=hdr["owner"],
                       json={"skill_slug": "bank-align", "inputs": {"period": "2026-12"}}).status_code == 200
    assert db.query(OpsTask).count() == 2
    # токен агента не открывает маршруты людей
    for method, url in (("get", f"/api/ops/companies/{ids['alfa']}/tasks"), ("get", f"/api/ops/tasks/{tid}"),
                        ("get", "/api/ops/skills"), ("post", "/api/ops/skills/sync")):
        assert getattr(client, method)(url, headers=AGENT).status_code == 404, url


def test_agent_returns_task_to_queue_and_failed(env):
    client, hdr, ids, *_ = env
    tid = client.post(f"/api/ops/companies/{ids['alfa']}/tasks", headers=hdr["owner"],
                      json={"skill_slug": "fno-100"}).json()["task"]["id"]
    client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT)
    # база занята другой сессией — вернуть в очередь
    r = client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT, json={"status": "queued"})
    assert r.json()["task"]["status"] == "queued" and r.json()["task"]["taken_at"] is None
    assert [i["id"] for i in client.get("/api/ops/agent/tasks", headers=AGENT).json()["items"]] == [tid]
    client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT)
    r = client.post(f"/api/ops/agent/tasks/{tid}/result", headers=AGENT,
                    json={"status": "failed", "error": "план не утверждён"})
    assert r.json()["task"]["status"] == "failed" and r.json()["task"]["error"] == "план не утверждён"


def test_take_ttl_3h(env):
    _, _, _, db, *_ = env
    c = db.query(OpsCompany).filter_by(slug="alfa").one()
    s = db.query(OpsSkill).filter_by(slug="fno-100").one()
    t, _ = ot.create_task(db, c, s, {}, None, None, by="cli", staff=False)
    ot.take(db, t)
    with pytest.raises(ot.TaskError):
        ot.take(db, t)
    t.taken_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2, minutes=59)
    db.commit()
    assert ot.free_tasks(db) == []
    with pytest.raises(ot.TaskError):
        ot.take(db, t)
    t.status = "running"
    t.taken_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3, minutes=1)
    db.commit()
    assert [x.id for x, _ in ot.free_tasks(db)] == [t.id]   # слушатель упал — снова свободно
    assert ot.take(db, t).status == "taken"


def test_cli_tasks_add_list(env, monkeypatch, capsys):
    client, _, _, db, Session, _ = env
    monkeypatch.setattr(cli, "SessionLocal", Session)
    monkeypatch.setattr(cli.Base.metadata, "create_all", lambda **k: None)
    monkeypatch.setattr(cli, "ensure_ops_schema", lambda e: [])
    assert cli.main(["tasks", "add", "--slug", "alfa", "--skill", "bank-align", "--period", "2026-11",
                     "--mode", "check"]) == 0
    assert cli.main(["tasks", "add", "--slug", "alfa", "--skill", "bank-align", "--period", "2026-11"]) == 1  # дубль
    assert cli.main(["tasks", "add", "--slug", "beta", "--skill", "gph-accrual", "--period", "2026-11"]) == 1  # applies_when
    assert cli.main(["tasks", "list"]) == 0
    out = capsys.readouterr().out
    assert "alfa | bank-align | check | queued" in out and "has_gph" in out
    # созданное из CLI агент берёт и закрывает; второй take — 409 (приёмка B-lite.1)
    tid = db.query(OpsTask).one().id
    assert client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT).status_code == 200
    assert client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT).status_code == 409
    assert client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT, json={"status": "running"}).status_code == 200
    assert client.post(f"/api/ops/agent/tasks/{tid}/result", headers=AGENT,
                       json={"status": "done", "result_summary": "ок"}).status_code == 200


# --- B-lite.3 (владелец 14.12.2026): description из SKILL.md, очередь по всем компаниям, период агента ---

def test_sync_description_from_skill_md(env):
    client, hdr, ids, db, Session, tmp_path = env
    d = tmp_path / "skills" / "bank-align"
    (d / "SKILL.md").write_text("---\nname: bank-align\ndescription: Выравнивание выписки — банк ↔ 1С.\n---\n\n# x\n",
                                encoding="utf-8")
    (tmp_path / "skills" / "fno-100" / "SKILL.md").write_text("# без шапки\n", encoding="utf-8")
    assert client.post("/api/ops/skills/sync", headers=hdr["owner"]).json()["updated"] == 1
    by = {s["slug"]: s for s in client.get("/api/ops/skills", headers=hdr["owner"]).json()["items"]}
    assert by["bank-align"]["description"] == "Выравнивание выписки — банк ↔ 1С."
    assert by["fno-100"]["description"] is None
    # битая шапка не роняет синхронизацию
    (tmp_path / "skills" / "gph-accrual" / "SKILL.md").write_text("---\ndescription: [\n---\n", encoding="utf-8")
    r = client.post("/api/ops/skills/sync", headers=hdr["owner"]).json()
    assert r["ok"] is True and r["total"] == 4


def test_tasks_all_admin_with_status_filter(env):
    client, hdr, ids, *_ = env
    t1 = client.post(f"/api/ops/companies/{ids['alfa']}/tasks", headers=hdr["owner"],
                     json={"skill_slug": "bank-align", "inputs": {"period": "2026-11"}}).json()["task"]["id"]
    t2 = client.post(f"/api/ops/companies/{ids['beta']}/tasks", headers=hdr["owner"],
                     json={"skill_slug": "bank-align", "inputs": {"period": "2026-11"}}).json()["task"]["id"]
    client.post(f"/api/ops/tasks/{t2}/cancel", headers=hdr["owner"])
    all_ = client.get("/api/ops/tasks", headers=hdr["owner"]).json()["items"]
    assert [i["id"] for i in all_] == [t2, t1] and all_[0]["slug"] == "beta" and "cost_usd" in all_[0]
    assert [i["id"] for i in client.get("/api/ops/tasks?status=queued", headers=hdr["owner"]).json()["items"]] == [t1]
    assert len(client.get("/api/ops/tasks?status=queued,cancelled", headers=hdr["owner"]).json()["items"]) == 2
    assert client.get("/api/ops/tasks?status=zzz", headers=hdr["owner"]).status_code == 400
    for who in ("staff", "client", "anon"):
        assert client.get("/api/ops/tasks", headers=hdr[who]).status_code == 404, who
    assert client.get("/api/ops/tasks", headers=AGENT).status_code == 404


def test_period_optional_and_agent_period(env, tmp_path):
    client, hdr, ids, db, Session, tp = env
    # манифест с необязательным периодом — задание без периода принимается
    (tp / "skills" / "bank-align" / "manifest.yaml").write_text(
        BANK_ALIGN.replace("required: true\n    label: Период", "required: false\n    label: Период"), encoding="utf-8")
    client.post("/api/ops/skills/sync", headers=hdr["owner"])
    r = client.post(f"/api/ops/companies/{ids['alfa']}/tasks", headers=hdr["owner"],
                    json={"skill_slug": "bank-align", "inputs": {"period": ""}})
    assert r.status_code == 200, r.text
    t = r.json()["task"]
    assert (t["inputs"], t["period"], t["period_by_agent"]) == ({}, None, False)
    tid = t["id"]
    client.post(f"/api/ops/agent/tasks/{tid}/take", headers=AGENT, json={})
    s = client.post(f"/api/ops/agent/tasks/{tid}/status", headers=AGENT,
                    json={"status": "running", "note": "период 01.11–30.11.2026"}).json()["task"]
    assert (s["period"], s["period_by_agent"]) == ("01.11–30.11.2026", True)
    d = client.post(f"/api/ops/agent/tasks/{tid}/result", headers=AGENT, json={
        "status": "done", "result_summary": "Период: 01.11.2026–30.11.2026 (определён агентом). Сверено."}).json()["task"]
    assert (d["period"], d["period_by_agent"]) == ("01.11.2026–30.11.2026", True)
    # «Начать с даты» без периода агента — «с …»
    (tp / "skills" / "fno-100" / "manifest.yaml").write_text(
        FNO.replace("inputs: []", "inputs:\n  - name: start_date\n    type: date\n    required: false"), encoding="utf-8")
    client.post("/api/ops/skills/sync", headers=hdr["owner"])
    t3 = client.post(f"/api/ops/companies/{ids['alfa']}/tasks", headers=hdr["owner"],
                     json={"skill_slug": "fno-100", "inputs": {"start_date": "2026-11-01"}}).json()["task"]
    assert (t3["period"], t3["period_by_agent"]) == ("с 2026-11-01", False)
    # заданный человеком период — как есть
    t2 = client.post(f"/api/ops/companies/{ids['beta']}/tasks", headers=hdr["owner"],
                     json={"skill_slug": "bank-align", "inputs": {"period": "2026-10"}}).json()["task"]
    assert (t2["period"], t2["period_by_agent"]) == ("2026-10", False)
    # обязательный по манифесту инпут по-прежнему обязателен
    r = client.post(f"/api/ops/companies/{ids['alfa']}/tasks", headers=hdr["owner"],
                    json={"skill_slug": "gph-accrual", "inputs": {}})
    assert r.status_code == 400 and "period" in r.json()["detail"]

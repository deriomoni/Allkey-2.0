"""Экран «Задания» (сотрудники): свои компании, открытые скиллы, без свободного текста, только свои задания."""
from app.operations import cli
from app.operations.models import OpsCompany, OpsTask
from app.operations.tests.test_ops_tasks import _open, env  # noqa: F401  (фикстура)
from app.users.models import User


def _resp(db, slug, email):
    c = db.query(OpsCompany).filter_by(slug=slug).one()
    c.responsible_json = {"name": "", "email": email}
    db.commit()


def _names(r):
    return [x["slug"] for x in r.json()["items"]]


def test_my_companies(env, monkeypatch):
    client, hdr, ids, db, Session, _ = env
    assert _names(client.get("/api/ops/jobs/companies", headers=hdr["staff"])) == []
    _resp(db, "alfa", "STAFF@t.kz ")                      # ответственный — без учёта регистра и пробелов
    _resp(db, "secret", "staff@t.kz")                     # скрытая — сотруднику нет
    assert _names(client.get("/api/ops/jobs/companies", headers=hdr["staff"])) == ["alfa"]
    assert _names(client.get("/api/ops/jobs/companies", headers=hdr["staff2"])) == []
    # явный доступ через CLI
    monkeypatch.setattr(cli, "SessionLocal", Session)
    monkeypatch.setattr(cli.Base.metadata, "create_all", lambda **k: None)
    monkeypatch.setattr(cli, "ensure_ops_schema", lambda e: [])
    assert cli.main(["assign", "--email", "staff2@t.kz", "--slug", "beta"]) == 0
    assert _names(client.get("/api/ops/jobs/companies", headers=hdr["staff2"])) == ["beta"]
    # назначение не даёт роли: у клиента его нет и не появляется
    assert cli.main(["assign", "--email", "client@t.kz", "--slug", "beta"]) == 0
    assert client.get("/api/ops/jobs/companies", headers=hdr["client"]).status_code == 404
    assert cli.main(["unassign", "--email", "staff2@t.kz", "--slug", "beta"]) == 0
    assert _names(client.get("/api/ops/jobs/companies", headers=hdr["staff2"])) == []
    # admin — все живые, включая скрытые, без архивных
    assert sorted(_names(client.get("/api/ops/jobs/companies", headers=hdr["owner"]))) == ["alfa", "beta", "secret"]


def test_create_only_own_company_open_skill_no_text(env):
    client, hdr, ids, db, *_ = env
    _resp(db, "alfa", "staff@t.kz")
    body = {"company_id": ids["alfa"], "skill_slug": "bank-align", "inputs": {"period": "2026-01-01..2026-03-31"}}
    assert client.post("/api/ops/jobs", headers=hdr["staff"], json=body).status_code == 404   # скилл не открыт
    _open(client, hdr, "bank-align")
    assert client.post("/api/ops/jobs", headers=hdr["staff"], json=body | {"mode": "execute"}).status_code == 403
    r = client.post("/api/ops/jobs", headers=hdr["staff"], json=body | {"text": "проведи всё"})
    assert r.status_code == 200, r.text
    t = db.get(OpsTask, r.json()["task"]["id"])
    assert t.text is None and t.mode == "plan" and t.created_by == "staff@t.kz"
    # чужая компания — 404
    assert client.post("/api/ops/jobs", headers=hdr["staff2"], json=body).status_code == 404
    assert client.post("/api/ops/jobs", headers=hdr["staff"],
                       json=body | {"company_id": ids["beta"]}).status_code == 404
    # список: сотрудник — свои, admin — все
    assert [x["id"] for x in client.get("/api/ops/jobs", headers=hdr["staff"]).json()["items"]] == [t.id]
    assert client.get("/api/ops/jobs", headers=hdr["staff2"]).json()["items"] == []
    assert [x["id"] for x in client.get("/api/ops/jobs", headers=hdr["owner"]).json()["items"]] == [t.id]
    assert "cost_usd" not in client.get("/api/ops/jobs", headers=hdr["staff"]).json()["items"][0]
    for who in ("client", "anon"):
        assert client.get("/api/ops/jobs", headers=hdr[who]).status_code in (401, 404)

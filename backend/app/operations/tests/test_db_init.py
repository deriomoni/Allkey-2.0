"""Схема и сиды — один раз до воркеров (cli schema-init в entrypoint), воркеры при SCHEMA_INIT_DONE=1 их не трогают."""
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

import app.database as database
from app import db_init
from app.operations import cli

BACKEND = Path(__file__).resolve().parents[3]


def _engine(tmp_path):
    return create_engine(f"sqlite:///{tmp_path / 'init.db'}")


def test_init_db_creates_all_tables_and_is_idempotent(tmp_path, monkeypatch):
    eng = _engine(tmp_path)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=eng))
    db_init.init_db(eng)
    tables = set(inspect(eng).get_table_names())
    assert {"users", "services", "ops_companies", "ops_skills", "ops_tasks", "ops_cabinet_queue", "user_roles"} <= tables
    with eng.connect() as c:
        n = c.exec_driver_sql("select count(*) from services").scalar()
    assert n > 0                                   # сиды выполнены
    assert db_init.init_db(eng) == []              # повторный запуск — без ошибок и без DDL
    with eng.connect() as c:
        assert c.exec_driver_sql("select count(*) from services").scalar() == n   # сиды не задвоились


def test_cli_schema_init(tmp_path, monkeypatch, capsys):
    eng = _engine(tmp_path)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=eng))
    monkeypatch.setattr(cli, "engine", eng)
    assert cli.main(["schema-init"]) == 0
    assert "schema-init: OK" in capsys.readouterr().out
    assert "ops_tasks" in inspect(eng).get_table_names()


def test_lifespan_skips_schema_when_entrypoint_did_it(monkeypatch):
    import app.main as main
    calls = []
    monkeypatch.setattr(main, "init_db", lambda e: calls.append(e))
    monkeypatch.setenv("SCHEMA_INIT_DONE", "1")
    with TestClient(main.app):
        pass
    assert calls == []                             # воркер схему не трогает
    monkeypatch.delenv("SCHEMA_INIT_DONE")
    with TestClient(main.app):
        pass
    assert len(calls) == 1                         # локальный запуск без entrypoint — как раньше


def test_entrypoint_runs_schema_init_before_server():
    script = (BACKEND / "docker-entrypoint.sh").read_text(encoding="utf-8")
    lines = [ln.strip() for ln in script.splitlines() if ln.strip() and not ln.startswith("#")]
    assert lines == ["set -e", "python -m app.operations.cli schema-init", "export SCHEMA_INIT_DONE=1", 'exec "$@"']
    docker = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
    assert 'ENTRYPOINT ["docker-entrypoint.sh"]' in docker
    main_src = (BACKEND / "app" / "main.py").read_text(encoding="utf-8")
    assert "Base.metadata.create_all(" not in main_src     # на уровне модуля воркер таблиц не создаёт

"""Инициализация базы — один раз до старта воркеров uvicorn (владелец, 11.12.2026).

Раньше create_all, ADD COLUMN и сиды выполнял каждый воркер при старте; два воркера (`--workers 2`)
гонялись за создание новой таблицы и второй падал с UniqueViolation (pg_type_typname_nsp_index) —
так было 23.11 и 11.12.2026 при выкатке новых таблиц. Теперь в контейнере backend это делает
`python -m app.operations.cli schema-init` в docker-entrypoint.sh перед uvicorn, а воркеры при
SCHEMA_INIT_DONE=1 схему не трогают. Без этой переменной (локальный запуск, тесты) воркер
делает то же самое сам — как раньше.
Alembic в проекте нет: только create_all (новые таблицы) и ensure_*_schema (новые колонки).
"""
from __future__ import annotations

import logging
import os
from typing import List

logger = logging.getLogger("app.db_init")

SCHEMA_INIT_ENV = "SCHEMA_INIT_DONE"


def import_models() -> None:
    """Все модели — чтобы create_all видел все таблицы (тот же список, что был в main.py)."""
    import app.users.models  # noqa: F401
    import app.licenses.models  # noqa: F401
    import app.settings.models  # noqa: F401
    import app.services.models  # noqa: F401
    import app.personnel.models  # noqa: F401
    import app.changelog.models  # noqa: F401
    import app.operations.models  # noqa: F401


def init_schema(engine) -> List[str]:
    """create_all (новые таблицы, checkfirst) + аддитивные ADD COLUMN. Возвращает выполненные DDL колонок."""
    from app.database import Base
    from app.operations.schema_sync import ensure_ops_schema
    from app.personnel.schema_sync import ensure_personnel_schema

    import_models()
    Base.metadata.create_all(bind=engine, checkfirst=True)
    return list(ensure_personnel_schema(engine) or []) + list(ensure_ops_schema(engine) or [])


def seed_all() -> None:
    """Идемпотентные сиды: реестр сервисов, журнал изменений, должности, роль admin модуля «Операции»."""
    from app.changelog.router import seed_changelog
    from app.database import SessionLocal
    from app.operations.access import ensure_admin_from_env
    from app.personnel.crud import seed_positions
    from app.services.router import seed_services

    db = SessionLocal()
    try:
        seed_services(db)
        seed_changelog(db)
        seed_positions(db)
        ensure_admin_from_env(db)   # роль admin модуля — только OPS_ADMIN_USER_ID (ТЗ 1.1)
    finally:
        db.close()


def init_db(engine) -> List[str]:
    ddl = init_schema(engine)
    seed_all()
    return ddl


def done_by_entrypoint() -> bool:
    return os.environ.get(SCHEMA_INIT_ENV) == "1"

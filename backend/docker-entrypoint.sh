#!/bin/sh
# Схема и сиды — один раз до воркеров uvicorn (app/db_init.py). Ошибка — контейнер не стартует.
set -e
python -m app.operations.cli schema-init
export SCHEMA_INIT_DONE=1
exec "$@"

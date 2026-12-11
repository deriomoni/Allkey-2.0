import os
import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.database import Base, engine  # noqa: F401
from app.db_init import done_by_entrypoint, init_db
from app.auth.router import router as auth_router
from app.users.router import router as users_router
from app.reconciliation.router import router as reconciliation_router, cleanup_task
from app.licenses.router import router as licenses_router
from app.settings.router import router as settings_router
from app.services.router import router as services_router
from app.personnel.router import router as personnel_router
from app.personnel.crud import crud_router as personnel_crud_router
from app.f10104.router import router as f10104_router
from app.rates.router import router as rates_router
from app.changelog.router import router as changelog_router
from app.operations.router import router as ops_router, ext_router as ops_ext_router
from app.operations.access import OpsGateMiddleware
from app.operations.kgd import install_log_mask as ops_kgd_log_mask
# Import models so they are registered with Base.metadata
import app.licenses.models  # noqa: F401
import app.settings.models  # noqa: F401
import app.services.models  # noqa: F401
import app.personnel.models  # noqa: F401
import app.changelog.models  # noqa: F401
import app.operations.models  # noqa: F401  (ops_companies, ops_company_reports, user_roles)

# Таблицы, колонки и сиды создаёт `cli schema-init` в docker-entrypoint.sh — один раз до воркеров
# (app/db_init.py). Без SCHEMA_INIT_DONE=1 (локальный запуск) — сам воркер в lifespan, как раньше.


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Схема и сиды: в контейнере их уже сделал entrypoint (два воркера больше не гоняются за create_all);
    # при локальном запуске без entrypoint — здесь, как раньше.
    if not done_by_entrypoint():
        init_db(engine)
    ops_kgd_log_mask()
    # Startup: launch background cleanup
    task = asyncio.create_task(cleanup_task())
    yield
    # Shutdown: cancel cleanup
    task.cancel()


app = FastAPI(
    title="Reconciliation Tool API",
    description="API for accounting data reconciliation",
    version="1.0.0",
    lifespan=lifespan
)

# CORS: read from env (production) or use dev defaults
cors_env = os.getenv("CORS_ORIGINS", "")
cors_origins = [o.strip() for o in cors_env.split(",") if o.strip()] if cors_env else [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

# Гейт /api/ops/* (404 всем, кроме admin модуля). Добавлен до CORS, чтобы CORS был
# внешним слоем и ответы гейта тоже получали CORS-заголовки.
app.add_middleware(OpsGateMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(auth_router)
app.include_router(ops_ext_router)
app.include_router(users_router)
app.include_router(reconciliation_router)
app.include_router(licenses_router)
app.include_router(settings_router)
app.include_router(services_router)
app.include_router(personnel_router)
app.include_router(personnel_crud_router)
# f10104 хранит только справочник в файле — моделей и таблиц у модуля нет.
app.include_router(f10104_router)
# Курсы НБ РК — общий сервис, доступен любому аутентифицированному пользователю.
app.include_router(rates_router)
app.include_router(changelog_router)
# Модуль «Операции», этап A — реестр компаний. Весь /api/ops/* за OpsGateMiddleware.
app.include_router(ops_router)


@app.get("/")
async def root():
    return {"message": "Reconciliation Tool API", "version": "1.0.0"}


@app.get("/health")
async def health_check():
    return {"status": "healthy"}

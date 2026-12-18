"""Настройки модуля — только из окружения/.env, без значений по умолчанию, раскрывающих данные."""
from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/operations/config.py → корень репозитория Allkey
_REPO_ROOT = Path(__file__).resolve().parents[3]


class OpsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Путь к локальному клону arty-ops (там clients/*/client.yaml и scripts/validate_cards.py).
    arty_ops_path: str = ""
    # user_id владельца, которому при старте выдаётся роль admin модуля. Больше никому.
    ops_admin_user_id: Optional[int] = None
    # Решения по обязательствам коммитятся в клон arty-ops от имени системы; пушить ли сразу.
    # Локально — false (коммит остаётся в клоне), на сервере включает владелец.
    ops_repo_push: bool = False
    # Ветка клона allkey-ops для решений из панели (на сервере — prod-decisions). Пусто — без проверки,
    # push в текущую ветку. Порядок слияния prod-decisions → main — allkey-ops docs/prod-decisions.md.
    ops_repo_branch: str = ""
    # Собранный отдельный бандл фронта модуля (npm run build:ops).
    ops_ui_bundle_path: str = str(_REPO_ROOT / "frontend" / "dist-ops" / "ops.js")
    # API КГД «Сведения по контрагентам». Токен — только локально (backend/.env), на сервер не переносится.
    kgd_api_token: Optional[SecretStr] = None
    kgd_api_url: str = "https://kgd.gov.kz/services/isnaportal/public/get-sur-data"
    # Токен исполнителя (владелец, 25.11.2026; задания B-lite — 11.12.2026): заголовок X-Ops-Agent-Token открывает
    # ТОЛЬКО маршруты ops_agent_*: очередь кабинета (knp-watch) и задания (ops_agent_tasks_*, ops_agent_task_*). Только в .env сервера, в репозиторий не кладётся, не логируется.
    # Пусто или короче 32 символов — вход по токену выключен.
    ops_agent_token: Optional[SecretStr] = None

    # Этап 2 (docs/tz-ops-browser-sessions.md): серверный браузер. Выключен — всё работает как этап 1 (Chrome
    # администратора). Включает владелец после замера ресурсов. browserd — отдельный сервис compose
    # (docker-compose.browser.yml), общий секрет — только в .env сервера.
    ops_browser_enabled: bool = False
    ops_browserd_url: str = "http://browserd:8090"
    ops_browserd_token: Optional[SecretStr] = None
    # адрес экрана для iframe (nginx api.allkey.kz/browser/ → browserd)
    ops_browser_public_url: str = "https://api.allkey.kz/browser"
    # одновременно. Пилот (владелец, 18.12.2026): 1 — сервер 4 ГБ; при 8 ГБ (все 6 сотрудников) — 2–3
    ops_browser_max_sessions: int = 1
    ops_browser_session_max_min: int = 60
    ops_browser_idle_min: int = 10
    # пилот: только эти компании (slug через запятую) идут в серверный браузер; пусто — все с «Запуск: на сервере»
    ops_browser_only: str = ""
    # true — задания сотрудников идут в серверный браузер по всем компаниям «Запуск: на сервере», без фильтра
    # OPS_BROWSER_ONLY; задания администратора — по-прежнему этап 1 (ноутбук), кроме компаний из OPS_BROWSER_ONLY.
    ops_browser_staff: bool = False
    # Хосты 1С, недоступные с сервера (хостинг не пускает IP сервера): такие компании — этап 1 (ноутбук).
    # Точное совпадение имени хоста, через запятую. 18.12.2026: host1c.kz (c01.host1c.kz при этом доступен).
    ops_browser_skip_hosts: str = ""
    ops_staff_runs_per_day: int = 10           # запусков на сотрудника в сутки

    # Письма об уведомлениях из кабинета налогоплательщика (владелец, 18.12.2026). SMTP ящика-отправителя —
    # только в .env сервера. Пусто — письма не уходят (ответ /agent/notify это сообщает).
    ops_notify_email: str = ""
    ops_mail_from: str = ""
    ops_smtp_host: str = ""
    ops_smtp_port: int = 587
    ops_smtp_user: str = ""
    ops_smtp_password: Optional[SecretStr] = None


@lru_cache()
def get_ops_settings() -> OpsSettings:
    return OpsSettings()

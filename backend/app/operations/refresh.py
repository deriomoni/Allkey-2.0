"""Синхронизация сайта сразу после прогона скилла (владелец, 18.12.2026).

Раньше после прогона карточка уходила в main allkey-ops, а на сайте её видно только после ручного шага на сервере
(`git pull origin main` в клоне + push prod-decisions + «Синхронизировать» в «Служебном»). Теперь исполнитель
после коммита вызывает POST /agent/sync — тот же порядок делает бэкенд:

1. клон на ветке OPS_REPO_BRANCH (prod-decisions) — иначе стоп;
2. `git pull --no-edit origin main` — слияние; конфликт → merge --abort, сайт не трогается, ошибка в ответе;
3. push prod-decisions (при OPS_REPO_PUSH), чтобы решения из панели и прогоны не разъехались;
4. синхронизация компаний (с валидатором) и скиллов — как кнопки в «Служебном».

Под общим замком с решениями из панели: коммит решения и слияние main не идут одновременно.
"""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.operations.config import get_ops_settings
from app.operations.obligations import SYSTEM_AUTHOR, ObligationError, _git, _lock, check_branch
from app.operations.skills import sync_skills
from app.operations.sync import SyncConfigError, repo_path, sync_companies

logger = logging.getLogger(__name__)


def refresh_from_main(db: Session) -> dict:
    try:
        root = repo_path()
    except SyncConfigError as e:
        return {"ok": False, "stage": "config", "error": str(e)}
    name, email = SYSTEM_AUTHOR
    with _lock:
        try:
            check_branch(root)
        except ObligationError as e:
            return {"ok": False, "stage": "branch", "error": str(e)}
        before = _git(root, "rev-parse", "--short", "HEAD").stdout.decode().strip()
        pull = _git(root, "-c", f"user.name={name}", "-c", f"user.email={email}",
                    "pull", "--no-edit", "--no-rebase", "origin", "main")
        if pull.returncode != 0:
            _git(root, "merge", "--abort")
            logger.warning("ops refresh: pull origin main failed")
            return {"ok": False, "stage": "pull", "error": "не удалось слить main в клон (конфликт или сеть) — "
                    "нужен ручной разбор на сервере; сайт не изменён"}
        after = _git(root, "rev-parse", "--short", "HEAD").stdout.decode().strip()
        pushed = None
        s = get_ops_settings()
        if s.ops_repo_push and after != before:
            branch = (s.ops_repo_branch or "").strip()
            args = ["push", "-q", "origin", f"HEAD:refs/heads/{branch}"] if branch else ["push", "-q"]
            pushed = _git(root, *args).returncode == 0
    companies = sync_companies(db).as_dict()
    skills = sync_skills(db).as_dict()
    return {"ok": bool(companies.get("ok")) and bool(skills.get("ok")), "stage": "done",
            "head_before": before, "head_after": after, "pushed": pushed,
            "companies": companies, "skills": skills}

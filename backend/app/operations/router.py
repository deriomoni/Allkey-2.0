"""API `/api/ops/*` (этап A). Доступ решает OpsGateMiddleware по ROUTE_PERMISSIONS;
`require_ops_admin` в каждом обработчике — вторая линия обороны.

Поиск по реестру делается на клиенте: названия компаний не должны попадать в URL,
а значит и в access-логи.
"""
from __future__ import annotations

import datetime as dt
import logging
import json
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.database import SessionLocal, get_db
from app.operations.access import (
    company_visible, effective_roles, filter_fields, is_ops_admin, list_admins, list_staff, require_ops_admin,
    require_ops_agent, require_ops_user, sees_hidden, visible_companies,
)
from app.operations import companies_xlsx
from app.operations.config import get_ops_settings
from app.operations.models import OpsCompany, OpsCompanyReport, OpsObligationFlag, OpsSkill, OpsTask
from app.operations import tasks as ops_tasks
from app.operations import jobs as ops_jobs
from app.operations import browser as ops_browser
from app.operations import mail as ops_mail
from app.operations.refresh import refresh_from_main
from app.operations.skills import applies_failures, skill_dict, sync_skills
from app.operations import obligations as obl
from app.operations import card_edit
from app.operations import staff_edits
from app.operations import kgd
from app.operations import cabinet_queue as cq
from app.operations.sync import sync_one
from app.operations.reports_import import commit_rows, match_rows, parse_workbook
from app.operations.sync import sync_companies
from app.users.models import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ops", tags=["ops"])

DRIVE_FOLDER_URL = "https://drive.google.com/drive/folders/{}"
MAX_UPLOAD = 10 * 1024 * 1024


def _iso(v) -> Optional[str]:
    return v.isoformat() if isinstance(v, (dt.date, dt.datetime)) else v


def _drive_url(folder_id: Optional[str]) -> Optional[str]:
    return DRIVE_FOLDER_URL.format(folder_id) if folder_id else None


def _plan_forms(db: Session, ids=None) -> dict:
    """{company_id: {форма}} — строки плана (source=plan) на текущий год; «не требуется» не считается.
    Строки без года в периоде («не описан») тоже план этого года."""
    year = str(dt.date.today().year)
    q = db.query(OpsCompanyReport.company_id, OpsCompanyReport.form, OpsCompanyReport.period).filter(
        OpsCompanyReport.source == "plan", OpsCompanyReport.status != "not_required")
    if ids is not None:
        q = q.filter(OpsCompanyReport.company_id.in_(list(ids)))
    out: dict = {}
    for cid, form, period in q.all():
        p = str(period or "")
        if p.startswith(year) or not any(ch.isdigit() for ch in p[:4]):
            out.setdefault(cid, set()).add(form)
    return out


def _list_item(c: OpsCompany, plan: Optional[dict] = None) -> dict:
    """plan — {company_id: {форма}} из _plan_forms: тогда «Формы» = tax.forms ∪ план, и у живой компании без
    плана на текущий год — plan_missing («план не рассчитан»)."""
    resp = c.responsible_json or {}
    accountant = (c.card_json or {}).get("accountant") or ""
    return {
        "id": c.id,
        "slug": c.slug,
        "name": c.name,
        "name_official": bool(str((c.card_json or {}).get("name") or "").strip()),
        "legal_name": c.legal_name,
        "bin": c.bin,
        "aliases": c.aliases or [],
        "folder_name": c.drive_folder_name,
        "tax_regime": c.tax_regime,
        "vat_payer": c.vat_payer,
        "responsible": (resp.get("name") or "").strip() or accountant.strip() or None,
        "active": c.active,
        "missing_in_repo": c.missing_in_repo,
        "hidden": bool(c.hidden),
        "drive_url": _drive_url(c.drive_root_folder_id),
        "forms": companies_xlsx.merged_forms(c.card_json or {}, (plan or {}).get(c.id)) if plan is not None
        else companies_xlsx.card_forms(c.card_json or {}),
        "plan_missing": bool(plan is not None and c.active and not (plan or {}).get(c.id)),
        "vat_date": companies_xlsx.card_vat_date(c.card_json or {}),
    }


@router.get("/companies", name="ops_list_companies")
def list_companies(user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    roles = effective_roles(db, user)
    items = visible_companies(db, roles).order_by(OpsCompany.active.desc(), OpsCompany.name).all()
    ids = {c.id for c in items}
    suspected = {
        cid: n for cid, n in db.query(OpsObligationFlag.company_id, func.count(OpsObligationFlag.id))
        .filter(OpsObligationFlag.status == "suspected")
        .group_by(OpsObligationFlag.company_id).all() if cid in ids
    }
    plan = _plan_forms(db)
    return {"items": [filter_fields(_list_item(c, plan) | {"suspected_count": suspected.get(c.id, 0)}, roles)
                      for c in items]}


def _flag(f: OpsObligationFlag) -> dict:
    return {
        "idx": f.idx, "form": f.form, "status": f.status, "period": f.period,
        "trigger": f.trigger_json or [], "source": f.source, "raised_at": f.raised_at,
        "decided_by": f.decided_by, "decided_at": f.decided_at, "reason": f.reason,
    }


def _card_flag(c: OpsCompany, idx: int) -> dict:
    flags = (c.card_json or {}).get("obligation_flags") or []
    return flags[idx] if 0 <= idx < len(flags) and isinstance(flags[idx], dict) else {}


@router.get("/companies/{company_id}", name="ops_get_company")
def get_company(company_id: int, user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    roles = effective_roles(db, user)
    c = visible_companies(db, roles).filter(OpsCompany.id == company_id).first()
    if c is None:
        raise HTTPException(status_code=404, detail="Not Found")
    reports = (
        db.query(OpsCompanyReport)
        .filter(OpsCompanyReport.company_id == c.id)
        .order_by(OpsCompanyReport.form, OpsCompanyReport.period)
        .all()
    )
    data = _list_item(c, _plan_forms(db, [c.id])) | {
        "card": c.card_json,
        "onec": {
            "kind": c.onec_kind, "url": c.onec_url, "login": c.onec_login, "note": c.onec_note,
            "run_on": c.run_on, "closed_through": _iso(c.closed_through),
        },
        "inactive_reason": c.inactive_reason,
        "inactive_since": _iso(c.inactive_since),
        "drive": {
            "folder_name": c.drive_folder_name,
            "root_url": _drive_url(c.drive_root_folder_id),
            "agent_url": _drive_url(c.drive_agent_folder_id),
        },
        "reports": [
            {
                "id": r.id, "form": r.form, "period": r.period, "status": r.status,
                "raw_value": r.raw_value, "source": r.source,
                "evidence_url": f"https://drive.google.com/file/d/{r.evidence_drive_file_id}/view"
                if r.evidence_drive_file_id else None,
                "updated_at": _iso(r.updated_at),
            }
            for r in reports
        ],
        "synced_at": _iso(c.synced_at),
        "staff_notes": (c.card_json or {}).get("staff_notes") or [],
        "profile": (c.card_json or {}).get("profile") or None,
        # блок cabinet: — последняя проверка кабинета налогоплательщика (пишет knp-watch); null — не заходили
        "cabinet": (c.card_json or {}).get("cabinet") or None,
        "profile_url": _drive_url((((c.card_json or {}).get("systems") or {}).get("drive") or {}).get("profile_folder_id")),
        "obligations": [
            _flag(f) | {"raised_by": _card_flag(c, f.idx).get("raised_by")} for f in db.query(OpsObligationFlag)
            .filter(OpsObligationFlag.company_id == c.id).order_by(OpsObligationFlag.idx).all()
        ],
    }
    q = cq.open_entry(db, c.id)
    data["cabinet_queue"] = cq.entry_dict(q) if q else None  # только admin (VISIBLE_FIELDS сотрудника его не содержит)
    if not sees_hidden(roles):
        # Сотруднику — без закрытой папки _agent (ТЗ: только владелец) и без признака «скрытая».
        data["drive"] = {k: v for k, v in data["drive"].items() if k != "agent_url"}
        card = json.loads(json.dumps(data.get("card") or {}, default=str))
        card.pop("hidden", None)
        card.pop("cabinet", None)  # блок «Кабинет налогоплательщика» сотруднику пока не показываем (владелец 24.11.2026)
        ((card.get("systems") or {}).get("drive") or {}).pop("agent_folder_id", None)
        data["card"] = card
    return filter_fields(data, roles)


class ObligationIn(BaseModel):
    form: str
    period: str
    trigger: List[str]


class DecisionIn(BaseModel):
    form: str
    period: str
    reason: Optional[str] = None


def _company_or_404(db: Session, company_id: int, user: Optional[User] = None) -> OpsCompany:
    c = db.query(OpsCompany).filter(OpsCompany.id == company_id).first()
    if not company_visible(c, effective_roles(db, user) if user else set()):
        raise HTTPException(status_code=404, detail="Not Found")
    return c


def _decision(db: Session, c: OpsCompany, fn) -> dict:
    try:
        sha = fn()
    except obl.ObligationError as e:
        raise HTTPException(status_code=e.status, detail=str(e))
    sync_one(db, c.slug)
    return {"ok": True, "commit": sha}


def _user_label(user: User) -> str:
    return user.email


@router.post("/companies/{company_id}/obligations", name="ops_obligation_create")
def obligation_create(company_id: int, body: ObligationIn, user: User = Depends(require_ops_user),
                      db: Session = Depends(get_db)):
    """Поднять флаг «подозрение». admin — любая форма; сотрудник — только STAFF_FLAG_FORMS, основание
    обязательно (проверяет raise_flag). Подтверждает/снимает только admin."""
    c = _company_or_404(db, company_id, user)
    if is_ops_admin(db, user):
        return _decision(db, c, lambda: obl.raise_flag(c.slug, body.form, body.period, body.trigger, _user_label(user)))
    if body.form.strip() not in STAFF_FLAG_FORMS:
        raise HTTPException(status_code=400, detail="Сотрудник может поставить флаг только по формам: "
                            + ", ".join(STAFF_FLAG_FORMS))
    return _decision(db, c, lambda: obl.raise_flag(c.slug, body.form.strip(), body.period, body.trigger,
                                                   _user_label(user), source="employee"))


STAFF_FLAG_FORMS = ("101.04", "328.00", "700.00", "отчёт участника Астана Хаб")


class OnecIn(BaseModel):
    url: Optional[str] = None
    kind: Optional[str] = None
    note: Optional[str] = None
    reason: str


@router.post("/companies/{company_id}/onec", name="ops_company_onec_update")
def company_onec_update(company_id: int, body: OnecIn, user: User = Depends(require_ops_user),
                        db: Session = Depends(get_db)):
    """Адрес базы 1С (url, kind, note) с причиной; кто/когда — в systems.onec.edited и в коммите."""
    c = _company_or_404(db, company_id, user)
    return _decision(db, c, lambda: staff_edits.set_onec(c.slug, body.url, body.kind, body.note, body.reason,
                                                          _user_label(user)))


class NoteIn(BaseModel):
    text: str
    form: Optional[str] = None
    period: Optional[str] = None


@router.post("/companies/{company_id}/notes", name="ops_company_note_add")
def company_note_add(company_id: int, body: NoteIn, user: User = Depends(require_ops_user),
                     db: Session = Depends(get_db)):
    """Заметка по компании или к строке формы (form/period) — в staff_notes карточки, с автором и датой."""
    c = _company_or_404(db, company_id, user)
    return _decision(db, c, lambda: staff_edits.add_note(c.slug, body.text, _user_label(user), body.form, body.period))


@router.post("/companies/{company_id}/obligations/{idx}/confirm", name="ops_obligation_confirm")
def obligation_confirm(company_id: int, idx: int, body: DecisionIn, user: User = Depends(require_ops_admin),
                       db: Session = Depends(get_db)):
    c = _company_or_404(db, company_id, user)
    return _decision(db, c, lambda: obl.confirm_flag(c.slug, idx, body.form, body.period, _user_label(user)))


@router.post("/companies/{company_id}/obligations/{idx}/dismiss", name="ops_obligation_dismiss")
def obligation_dismiss(company_id: int, idx: int, body: DecisionIn, user: User = Depends(require_ops_admin),
                       db: Session = Depends(get_db)):
    c = _company_or_404(db, company_id, user)
    return _decision(db, c, lambda: obl.dismiss_flag(c.slug, idx, body.form, body.period, body.reason or "",
                                                     _user_label(user)))


class HiddenIn(BaseModel):
    hidden: bool


@router.post("/companies/{company_id}/hidden", name="ops_company_set_hidden")
def company_set_hidden(company_id: int, body: HiddenIn, user: User = Depends(require_ops_admin),
                       db: Session = Depends(get_db)):
    """Переключатель «скрытая» (ТЗ 1.1 п. 9): правка hidden в client.yaml коммитом от системы."""
    c = _company_or_404(db, company_id, user)
    try:
        sha = card_edit.set_hidden(c.slug, body.hidden, _user_label(user))
    except obl.ObligationError as e:
        raise HTTPException(status_code=e.status, detail=str(e))
    c = sync_one(db, c.slug)
    return {"ok": True, "hidden": bool(c.hidden), "commit": sha}


class CabinetQueueIn(BaseModel):
    note: Optional[str] = None


class CabinetDoneIn(BaseModel):
    result: Optional[str] = None


@router.get("/cabinet-queue", name="ops_cabinet_queue_list")
def cabinet_queue_list(user: User = Depends(require_ops_admin), db: Session = Depends(get_db)):
    return {"items": [cq.entry_dict(e, c) for e, c in cq.open_entries(db)]}


@router.post("/companies/{company_id}/cabinet-queue", name="ops_cabinet_queue_add")
def cabinet_queue_add(company_id: int, body: CabinetQueueIn, user: User = Depends(require_ops_admin),
                      db: Session = Depends(get_db)):
    c = _company_or_404(db, company_id, user)
    try:
        e, created = cq.enqueue(db, c, "manual", body.note, by=user.email)
    except cq.QueueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    return {"ok": True, "created": created, "entry": cq.entry_dict(e)}


@router.post("/cabinet-queue/{entry_id}/done", name="ops_cabinet_queue_done")
def cabinet_queue_done(entry_id: int, body: CabinetDoneIn, user: User = Depends(require_ops_admin),
                       db: Session = Depends(get_db)):
    from app.operations.models import OpsCabinetQueue
    e = db.query(OpsCabinetQueue).filter(OpsCabinetQueue.id == entry_id).first()
    if e is None:
        raise HTTPException(status_code=404, detail="Not Found")
    try:
        cq.mark_done(db, e, by=user.email, result=body.result or "снято вручную")
    except cq.QueueError as err:
        raise HTTPException(status_code=409, detail=str(err))
    return {"ok": True, "entry": cq.entry_dict(e)}


# --- Исполнитель knp-watch по токену OPS_AGENT_TOKEN: только очередь кабинета (владелец, 25.11.2026) ---

@router.get("/agent/cabinet-queue", name="ops_agent_queue_list")
def agent_queue_list(agent: str = Depends(require_ops_agent), db: Session = Depends(get_db)):
    """Открытые записи очереди: id записи, slug, название, БИН, причина, когда поставлена, последняя проверка."""
    return {"items": [cq.entry_dict(e, c) for e, c in cq.open_entries(db)]}


@router.post("/agent/cabinet-queue/{entry_id}/take", name="ops_agent_queue_take")
def agent_queue_take(entry_id: int, agent: str = Depends(require_ops_agent), db: Session = Depends(get_db)):
    """Взять запись в работу (перед входом в кабинет). Уже взята другим меньше 2 ч назад или снята — 409."""
    from app.operations.models import OpsCabinetQueue
    e = db.query(OpsCabinetQueue).filter(OpsCabinetQueue.id == entry_id).first()
    if e is None:
        raise HTTPException(status_code=404, detail="Not Found")
    try:
        cq.take(db, e, agent)
    except cq.QueueError as err:
        raise HTTPException(status_code=409, detail=str(err))
    return {"ok": True, "entry": cq.entry_dict(e)}


@router.post("/agent/cabinet-queue/{entry_id}/done", name="ops_agent_queue_done")
def agent_queue_done(entry_id: int, body: CabinetDoneIn, agent: str = Depends(require_ops_agent),
                     db: Session = Depends(get_db)):
    from app.operations.models import OpsCabinetQueue
    e = db.query(OpsCabinetQueue).filter(OpsCabinetQueue.id == entry_id).first()
    if e is None:
        raise HTTPException(status_code=404, detail="Not Found")
    try:
        cq.mark_done(db, e, by=agent, result=body.result or "пройдена")
    except cq.QueueError as err:
        raise HTTPException(status_code=409, detail=str(err))
    return {"ok": True, "entry": cq.entry_dict(e)}


# --- B-lite: скиллы и задания (владелец 11.12.2026, allkey-ops docs/tz-operations-b-lite.md) -----------

class SkillStaffIn(BaseModel):
    enabled: bool


class TaskIn(BaseModel):
    skill_slug: str
    inputs: Optional[dict] = None
    mode: Optional[str] = None
    text: Optional[str] = None


class TaskStatusIn(BaseModel):
    status: str
    note: Optional[str] = None


class TaskResultIn(BaseModel):
    status: str
    result_summary: Optional[str] = None
    journal_ref: Optional[str] = None
    docs_created: Optional[list] = None
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    cost_usd: Optional[float] = None
    plan_edits: Optional[int] = None
    error: Optional[str] = None


def _task_err(err: "ops_tasks.TaskError"):
    raise HTTPException(status_code=err.status, detail=str(err))


def _task_or_404(db: Session, task_id: int, user: Optional[User] = None):
    t = db.query(OpsTask).filter(OpsTask.id == task_id).first()
    if t is None:
        raise HTTPException(status_code=404, detail="Not Found")
    c = db.query(OpsCompany).filter(OpsCompany.id == t.company_id).first()
    if user is not None and not company_visible(c, effective_roles(db, user)):
        raise HTTPException(status_code=404, detail="Not Found")
    return t, c


@router.get("/skills", name="ops_skills_list")
def skills_list(company_id: Optional[int] = None, user: User = Depends(require_ops_user),
                db: Session = Depends(get_db)):
    """admin — все скиллы; сотрудник — только открытые ему (enabled_for_staff). С company_id — только применимые
    к карточке компании (applies_when)."""
    admin = is_ops_admin(db, user)
    q = db.query(OpsSkill)
    if not admin:
        q = q.filter(OpsSkill.enabled_for_staff.is_(True), OpsSkill.missing_in_repo.is_(False))
    card = None
    if company_id is not None:
        card = _company_or_404(db, company_id, user).card_json
    out = []
    for s in q.order_by(OpsSkill.slug).all():
        if card is not None and (s.missing_in_repo or applies_failures(s.applies_when, card)):
            continue
        d = skill_dict(s, full=admin)
        if not admin:
            d["mode_max"] = ops_tasks.staff_max_mode(s.mode_default)
        out.append(d)
    return {"items": out}


@router.post("/skills/sync", name="ops_skills_sync")
def skills_sync(user: User = Depends(require_ops_admin), db: Session = Depends(get_db)):
    return sync_skills(db).as_dict()


@router.post("/skills/{slug}/staff-enabled", name="ops_skill_staff_enabled")
def skill_staff_enabled(slug: str, body: SkillStaffIn, user: User = Depends(require_ops_admin),
                        db: Session = Depends(get_db)):
    s = db.query(OpsSkill).filter(OpsSkill.slug == slug).first()
    if s is None:
        raise HTTPException(status_code=404, detail="Not Found")
    s.enabled_for_staff = bool(body.enabled)
    db.commit()
    return {"ok": True, "skill": skill_dict(s)}


@router.post("/companies/{company_id}/tasks", name="ops_task_create")
def task_create(company_id: int, body: TaskIn, user: User = Depends(require_ops_user),
                db: Session = Depends(get_db)):
    c = _company_or_404(db, company_id, user)
    s = db.query(OpsSkill).filter(OpsSkill.slug == body.skill_slug).first()
    admin = is_ops_admin(db, user)
    try:
        t, warnings = ops_tasks.create_task(db, c, s, body.inputs, body.mode, body.text, by=user.email,
                                            staff=not admin)
    except ops_tasks.TaskError as err:
        _task_err(err)
    ops_browser.after_create(db, t, c, s, staff=not admin)
    db.refresh(t)
    return {"ok": True, "task": ops_tasks.task_dict(t, admin=admin), "warnings": warnings}


@router.get("/companies/{company_id}/tasks", name="ops_company_tasks")
def company_tasks(company_id: int, user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    c = _company_or_404(db, company_id, user)
    admin = is_ops_admin(db, user)
    ops_tasks.tick(db)
    return {"items": [ops_tasks.task_dict(t, admin=admin) for t in ops_tasks.company_tasks(db, c.id)]}


@router.get("/tasks", name="ops_tasks_all")
def tasks_all(status: Optional[str] = None, user: User = Depends(require_ops_admin), db: Session = Depends(get_db)):
    """Очередь заданий по всем компаниям («Служебное», admin). status — один или несколько через запятую."""
    st = [x.strip() for x in (status or "").split(",") if x.strip()]
    bad = [x for x in st if x not in ops_tasks.STATUSES]
    if bad:
        raise HTTPException(status_code=400, detail="статус: " + ", ".join(ops_tasks.STATUSES))
    return {"items": [ops_tasks.task_dict(t, c) for t, c in ops_tasks.all_tasks(db, st or None)]}


@router.get("/tasks/{task_id}", name="ops_task_get")
def task_get(task_id: int, user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    t, c = _task_or_404(db, task_id, user)
    return ops_tasks.task_dict(t, c, admin=is_ops_admin(db, user))


@router.post("/tasks/{task_id}/cancel", name="ops_task_cancel")
def task_cancel(task_id: int, user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    t, c = _task_or_404(db, task_id, user)
    admin = is_ops_admin(db, user)
    try:
        ops_tasks.cancel(db, t, by=user.email, is_admin=admin)
    except ops_tasks.TaskError as err:
        _task_err(err)
    return {"ok": True, "task": ops_tasks.task_dict(t, c, admin=admin)}


def _task_action(task_id: int, user: User, db: Session, fn):
    t, c = _task_or_404(db, task_id, user)
    admin = is_ops_admin(db, user)
    try:
        fn(db, t, by=user.email, is_admin=admin)
    except ops_tasks.TaskError as err:
        _task_err(err)
    return {"ok": True, "task": ops_tasks.task_dict(t, c, admin=admin)}


@router.post("/tasks/{task_id}/login-done", name="ops_task_login_done")
def task_login_done(task_id: int, user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    """«Готово» на баннере: человек сам вошёл в 1С во вкладке, которую открыл сайт. Пароль сюда не передаётся."""
    r = _task_action(task_id, user, db, ops_tasks.login_done)
    t = db.get(OpsTask, task_id)
    ops_browser.on_login_done(db, t)          # серверный браузер: только теперь воркер подключается к CDP
    db.refresh(t)
    r["task"] = ops_tasks.task_dict(t, db.get(OpsCompany, t.company_id), admin=is_ops_admin(db, user))
    return r


class ControlIn(BaseModel):
    control: str


@router.get("/tasks/{task_id}/viewer", name="ops_task_viewer")
def task_viewer(task_id: int, user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    """Одноразовая ссылка на экран серверного браузера (iframe). Только автор задания или admin.
    awaiting_login или «Забрать управление» — экран с вводом; пока работает агент — только наблюдение."""
    t, c = _task_or_404(db, task_id, user)
    if not is_ops_admin(db, user) and t.created_by != user.email:
        raise HTTPException(status_code=404, detail="Not Found")
    s = ops_browser.live_session(db, t.id)
    if s is None or s.state not in ("awaiting_login", "login_done", "running"):
        raise HTTPException(status_code=409, detail="экрана нет: браузер не запущен или уже закрыт")
    mode = "input" if s.state == "awaiting_login" or s.control == "human" else "watch"
    ops_browser.touch(db, t)
    url = f"{get_ops_settings().ops_browser_public_url.rstrip('/')}/s/{s.id}/?t={ops_browser.view_token(s.id, user.id, mode)}"
    return {"url": url, "mode": mode, "session": ops_browser.session_dict(s)}


@router.post("/tasks/{task_id}/control", name="ops_task_control")
def task_control(task_id: int, body: ControlIn, user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    """«Пауза» (paused), «Забрать управление» (human), «Вернуть агенту» (agent)."""
    t, c = _task_or_404(db, task_id, user)
    if not is_ops_admin(db, user) and t.created_by != user.email:
        raise HTTPException(status_code=404, detail="Not Found")
    try:
        s = ops_browser.set_control(db, t, body.control)
    except ops_tasks.TaskError as err:
        _task_err(err)
    return {"ok": True, "session": ops_browser.session_dict(s)}


# --- воркер серверного браузера: токен одного задания ------------------------------------------------------

def _worker_task(task_id: int, request: Request, db: Session):
    if not ops_browser.worker_token_ok(task_id, request.headers.get("x-ops-worker-token")):
        raise HTTPException(status_code=404, detail="Not Found")
    t = db.get(OpsTask, task_id)
    if t is None or t.run_on != "server":
        raise HTTPException(status_code=404, detail="Not Found")
    return t, db.get(OpsCompany, t.company_id)


@router.get("/worker/tasks/{task_id}", name="ops_worker_task_get")
def worker_task_get(task_id: int, request: Request, db: Session = Depends(get_db)):
    """Задание, управление (agent | paused | human) и «Подтвердить». Заодно — отметка жизни."""
    t, c = _worker_task(task_id, request, db)
    ops_browser.touch(db, t)
    s = ops_browser.live_session(db, t.id)
    return ops_tasks.task_dict(t, c) | {"onec_url": c.onec_url, "control": s.control if s else None,
                                         "session_state": s.state if s else None}


@router.post("/worker/tasks/{task_id}/status", name="ops_worker_task_status")
def worker_task_status(task_id: int, body: TaskStatusIn, request: Request, db: Session = Depends(get_db)):
    t, c = _worker_task(task_id, request, db)
    try:
        if t.status == "login_done":
            ops_tasks.take(db, t, by="agent-worker", worker=True)
        ops_tasks.set_status(db, t, body.status, body.note)
    except ops_tasks.TaskError as err:
        _task_err(err)
    s = ops_browser.live_session(db, t.id)
    if body.status == "awaiting_login":
        ops_browser.back_to_login(db, t)          # вход не обнаружен / сессия 1С истекла → воркер отключается
    elif s is not None and body.status in ("running", "waiting_approval"):
        s.state = "running"
        db.commit()
    ops_browser.touch(db, t)
    return {"ok": True, "task": ops_tasks.task_dict(t, c)}


def _refresh_after_worker() -> None:
    """Воркер уже запушил журнал прогона в main allkey-ops — сайт подтягивает его сам (как /agent/sync у слушателя).
    Своя сессия БД: запрос воркера к этому моменту закрыт. Сбой синхронизации итог задания не меняет."""
    db = SessionLocal()
    try:
        r = refresh_from_main(db)
        if not r.get("ok"):
            logger.warning("ops: синхронизация после воркера не прошла: %s", r.get("stage"))
    except Exception:          # noqa: BLE001 — фоновая задача не должна ронять процесс
        logger.exception("ops: синхронизация после воркера упала")
    finally:
        db.close()


@router.post("/worker/tasks/{task_id}/result", name="ops_worker_task_result")
def worker_task_result(task_id: int, body: TaskResultIn, request: Request, background: BackgroundTasks,
                       db: Session = Depends(get_db)):
    t, c = _worker_task(task_id, request, db)
    f = body.model_dump()
    status = f.pop("status")
    try:
        ops_tasks.set_result(db, t, status, **f)
    except ops_tasks.TaskError as err:
        _task_err(err)
    ops_browser.tick_browser(db)               # контейнер и профиль удаляются сразу
    background.add_task(_refresh_after_worker)  # журнал прогона уже в main — подтянуть на сайт
    return {"ok": True, "task": ops_tasks.task_dict(t, c)}


@router.post("/tasks/{task_id}/approve", name="ops_task_approve")
def task_approve(task_id: int, user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    return _task_action(task_id, user, db, ops_tasks.approve)


@router.post("/tasks/{task_id}/dismiss-banner", name="ops_task_dismiss_banner")
def task_dismiss_banner(task_id: int, user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    return _task_action(task_id, user, db, ops_tasks.dismiss_banner)


@router.get("/my/banners", name="ops_my_banners")
def my_banners(user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    """Баннер «ждёт входа» на любой странице сайта: операции автора со входом человеком. Состояние — с сервера.
    Из карточки — только публичный логин агента для подсказки (systems.onec.login) и адрес базы."""
    admin = is_ops_admin(db, user)
    roles = effective_roles(db, user)
    try:
        ops_browser.tick_browser(db)
    except ops_browser.BrowserError:
        pass
    skills = {s.slug: s.title for s in db.query(OpsSkill).all()}
    items = []
    for t, c in ops_tasks.my_banners(db, user.email):
        if not company_visible(c, roles):
            continue
        holder = ops_tasks.base_holder(db, t.onec_base, exclude_id=t.id) if t.status == "queued" else None
        items.append(ops_tasks.task_dict(t, c, admin=admin) | {
            "skill_title": skills.get(t.skill_slug), "onec_url": c.onec_url, "onec_login": c.onec_login,
            "base_busy_by": holder.id if holder else None,
            "browser": ops_browser.session_dict(ops_browser.last_session(db, t.id)) if t.run_on == "server" else None,
        })
    return {"items": items}


# --- Экран «Задания» (сотрудники): свои компании, открытые скиллы, без свободного текста ----------------

class JobIn(BaseModel):
    company_id: int
    skill_slug: str
    inputs: Optional[dict] = None
    mode: Optional[str] = None


@router.get("/jobs/companies", name="ops_jobs_companies")
def jobs_companies(user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    """Компании, по которым пользователь ставит задания: сотрудник — свои (ответственный или явный доступ)."""
    admin = is_ops_admin(db, user)
    return {"items": [{"id": c.id, "slug": c.slug, "name": c.name, "bin": c.bin, "has_onec": bool(c.onec_url)}
                      for c in ops_jobs.my_companies(db, user, admin)]}


@router.get("/jobs", name="ops_jobs_list")
def jobs_list(user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    """Задания: сотрудник — только свои, администратор — все."""
    admin = is_ops_admin(db, user)
    ops_tasks.tick(db)
    return {"items": [ops_tasks.task_dict(t, c, admin=admin) for t, c in ops_jobs.my_tasks(db, user, admin)]}


@router.post("/jobs", name="ops_jobs_create")
def jobs_create(body: JobIn, user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    admin = is_ops_admin(db, user)
    c = db.query(OpsCompany).filter(OpsCompany.id == body.company_id).first()
    if not ops_jobs.can_launch(db, user, admin, c):
        raise HTTPException(status_code=404, detail="Not Found")   # чужая компания для сотрудника не существует
    s = db.query(OpsSkill).filter(OpsSkill.slug == body.skill_slug).first()
    try:
        t, warnings = ops_tasks.create_task(db, c, s, body.inputs, body.mode, None, by=user.email, staff=not admin)
    except ops_tasks.TaskError as err:
        _task_err(err)
    ops_browser.after_create(db, t, c, s, staff=not admin)
    db.refresh(t)
    return {"ok": True, "task": ops_tasks.task_dict(t, c, admin=admin), "warnings": warnings}


# Исполнитель (слушатель на компьютере администратора) — тот же токен OPS_AGENT_TOKEN.

@router.get("/agent/tasks", name="ops_agent_tasks_list")
def agent_tasks_list(agent: str = Depends(require_ops_agent), db: Session = Depends(get_db)):
    """Свободные задания: в очереди и не взяты, или взяты больше 3 ч назад без сигнала. По requested_at."""
    return {"items": [ops_tasks.task_dict(t, c) for t, c in ops_tasks.free_tasks(db)]}


def _agent_task(db: Session, task_id: int):
    t = db.query(OpsTask).filter(OpsTask.id == task_id).first()
    if t is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return t, db.query(OpsCompany).filter(OpsCompany.id == t.company_id).first()


@router.post("/agent/sync", name="ops_agent_sync")
def agent_sync(db: Session = Depends(get_db)):
    """Сразу после прогона: слить main allkey-ops в клон сервера и синхронизировать сайт (владелец, 18.12.2026)."""
    return refresh_from_main(db)


class NotifyIn(BaseModel):
    slug: str
    key: str                     # устойчивый ключ уведомления: <slug>:<номер> или <slug>:<дата>:<вид>
    subject: str
    body: str
    urgent: bool = False


@router.post("/agent/notify", name="ops_agent_notify")
def agent_notify(body: NotifyIn, db: Session = Depends(get_db)):
    """Письмо о новом уведомлении из кабинета налогоплательщика на OPS_NOTIFY_EMAIL. Дубликаты отсекаются по key."""
    c = db.query(OpsCompany).filter(OpsCompany.slug == body.slug).first()
    if c is None:
        raise HTTPException(status_code=404, detail="Not Found")
    key = body.key if body.key.startswith(c.slug + ":") else f"{c.slug}:{body.key}"
    return ops_mail.notify_notice(db, c.name, key, body.subject, body.body, body.urgent)


@router.get("/agent/login-wait", name="ops_agent_login_wait")
def agent_login_wait(agent: str = Depends(require_ops_agent), db: Session = Depends(get_db)):
    """Задания, ждущие входа: слушатель открывает вкладку базы в своей группе Chrome и ничего в ней не читает.
    Только то, что нужно для вкладки: id, slug, адрес базы, открыта ли уже вкладка."""
    return {"items": [{"id": t.id, "slug": c.slug, "skill_slug": t.skill_slug, "onec_url": c.onec_url,
                       "tab_opened_at": t.tab_opened_at.isoformat() if t.tab_opened_at else None}
                      for t, c in ops_tasks.login_waiting(db)]}


@router.post("/agent/tasks/{task_id}/tab-opened", name="ops_agent_task_tab_opened")
def agent_task_tab_opened(task_id: int, agent: str = Depends(require_ops_agent), db: Session = Depends(get_db)):
    t, c = _agent_task(db, task_id)
    try:
        ops_tasks.tab_opened(db, t)
    except ops_tasks.TaskError as err:
        _task_err(err)
    return {"ok": True, "task": ops_tasks.task_dict(t, c)}


@router.get("/agent/tasks/{task_id}", name="ops_agent_task_get")
def agent_task_get(task_id: int, agent: str = Depends(require_ops_agent), db: Session = Depends(get_db)):
    """Одно задание: слушатель смотрит, не отменено ли оно и нажато ли «Подтвердить» (approved_at)."""
    t, c = _agent_task(db, task_id)
    ops_tasks.tick(db)
    db.refresh(t)
    return ops_tasks.task_dict(t, c) | {"onec_url": c.onec_url if c else None}


@router.post("/agent/tasks/{task_id}/take", name="ops_agent_task_take")
def agent_task_take(task_id: int, agent: str = Depends(require_ops_agent), db: Session = Depends(get_db)):
    t, c = _agent_task(db, task_id)
    try:
        ops_tasks.take(db, t)
    except ops_tasks.TaskError as err:
        _task_err(err)
    return {"ok": True, "task": ops_tasks.task_dict(t, c)}


@router.post("/agent/tasks/{task_id}/status", name="ops_agent_task_status")
def agent_task_status(task_id: int, body: TaskStatusIn, agent: str = Depends(require_ops_agent),
                      db: Session = Depends(get_db)):
    t, c = _agent_task(db, task_id)
    try:
        ops_tasks.set_status(db, t, body.status, body.note)
    except ops_tasks.TaskError as err:
        _task_err(err)
    return {"ok": True, "task": ops_tasks.task_dict(t, c)}


@router.post("/agent/tasks/{task_id}/result", name="ops_agent_task_result")
def agent_task_result(task_id: int, body: TaskResultIn, agent: str = Depends(require_ops_agent),
                      db: Session = Depends(get_db)):
    t, c = _agent_task(db, task_id)
    f = body.model_dump()
    status = f.pop("status")
    try:
        ops_tasks.set_result(db, t, status, **f)
    except ops_tasks.TaskError as err:
        _task_err(err)
    return {"ok": True, "task": ops_tasks.task_dict(t, c)}


@router.get("/kgd/check", name="ops_kgd_check")
def kgd_check(bin: str, user: User = Depends(require_ops_admin)):
    """API КГД «Сведения по контрагентам» по БИН/ИИН (только admin; БИН в access-логе маскируется)."""
    try:
        return kgd.check(bin)
    except kgd.KgdError as e:
        raise HTTPException(status_code=e.status, detail=str(e))


@router.post("/companies/sync", name="ops_sync_companies")
def sync(user: User = Depends(require_ops_admin), db: Session = Depends(get_db)):
    return sync_companies(db).as_dict()


@router.get("/status", name="ops_sync_status")
def status(user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    roles = effective_roles(db, user)
    q = visible_companies(db, roles)
    total = q.count()
    active = q.filter(OpsCompany.active.is_(True)).count()
    last = db.query(func.max(OpsCompany.synced_at)).scalar()
    extra = {"hidden": db.query(OpsCompany).filter(OpsCompany.hidden.is_(True)).count()} if sees_hidden(roles) else {}
    return extra | {
        "total": total, "active": active, "inactive": total - active,
        "last_synced_at": _iso(last),
        "repo_configured": bool((get_ops_settings().arty_ops_path or "").strip()),
    }


@router.get("/admins", name="ops_list_admins")
def admins(user: User = Depends(require_ops_admin), db: Session = Depends(get_db)):
    """Кто сейчас имеет роль admin модуля — для блока в «Настройках»."""
    s = get_ops_settings()
    return {
        "items": list_admins(db),
        "env_admin_user_id": s.ops_admin_user_id,
        "staff": list_staff(db),
    }


@router.post("/reports/import/preview", name="ops_reports_import_preview")
async def import_preview(
    file: UploadFile = File(...), user: User = Depends(require_ops_admin), db: Session = Depends(get_db)
):
    content = await file.read(MAX_UPLOAD + 1)
    if len(content) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="Файл больше 10 МБ")
    try:
        parsed = parse_workbook(content)
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="Не удалось прочитать файл как xlsx")
    parsed["rows"] = match_rows(db, parsed["rows"])
    parsed["companies"] = [
        {"id": c.id, "name": c.name, "active": c.active}
        for c in db.query(OpsCompany).order_by(OpsCompany.name).all()
    ]
    return parsed


class CommitCell(BaseModel):
    period: str
    raw: Optional[str] = None
    status: str


class CommitRow(BaseModel):
    company_id: int
    form: str
    cells: List[CommitCell]


class CommitBody(BaseModel):
    rows: List[CommitRow]


@router.post("/reports/import/commit", name="ops_reports_import_commit")
def import_commit(body: CommitBody, user: User = Depends(require_ops_admin), db: Session = Depends(get_db)):
    return commit_rows(db, [r.model_dump() for r in body.rows])


@router.get("/me", name="ops_me")
def ops_me(user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    """Роль в модуле — бандлу, чтобы не рисовать сотруднику недоступное (защита — на сервере)."""
    return {"role": "admin" if is_ops_admin(db, user) else "staff"}


class ExportIn(BaseModel):
    ids: List[int]


@router.post("/companies/export", name="ops_companies_export")
def companies_export(body: ExportIn, user: User = Depends(require_ops_user), db: Session = Depends(get_db)):
    """xlsx текущего отфильтрованного списка: клиент присылает id строк в порядке экрана. Отбор — через
    visible_companies: скрытые у не-admin не попадут ни при каких id. Id — в теле, не в адресе."""
    roles = effective_roles(db, user)
    ids = list(dict.fromkeys(body.ids))[:5000]
    found = {c.id: c for c in visible_companies(db, roles).filter(OpsCompany.id.in_(ids)).all()} if ids else {}
    plan = _plan_forms(db, found.keys())
    items = [filter_fields(_list_item(found[i], plan), roles) for i in ids if i in found]
    data = companies_xlsx.export_xlsx(items)
    name = f"companies-{dt.date.today().isoformat()}.xlsx"
    return Response(content=data,
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@router.post("/companies/forms-import/preview", name="ops_forms_import_preview")
async def forms_import_preview(file: UploadFile = File(...), user: User = Depends(require_ops_admin),
                               db: Session = Depends(get_db)):
    """Шаг 1 импорта форм: разбор файла и план изменений. Ничего не пишет."""
    content = await file.read(MAX_UPLOAD + 1)
    if len(content) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="Файл больше 10 МБ")
    try:
        parsed = companies_xlsx.parse_xlsx(content)
    except obl.ObligationError as e:
        raise HTTPException(status_code=e.status, detail=str(e))
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="Не удалось прочитать файл как xlsx")
    plan = companies_xlsx.build_plan(db.query(OpsCompany).all(), parsed)
    plan["file_name"] = (file.filename or "")[:120]
    return plan


class FormsChange(BaseModel):
    company_id: int
    add: List[str] = []
    remove: List[str] = []


class FormsApplyIn(BaseModel):
    file_name: str = ""
    changes: List[FormsChange]
    companies_in_file: int = 0
    unmatched: int = 0
    discrepancies: int = 0
    blocked: int = 0


@router.post("/companies/forms-import/apply", name="ops_forms_import_apply")
def forms_import_apply(body: FormsApplyIn, user: User = Depends(require_ops_admin), db: Session = Depends(get_db)):
    """Шаг 2: применить изменения форм — коммит в prod-decisions клона, затем пересинхронизация карточек."""
    ids = [c.company_id for c in body.changes]
    slugs = {c.id: c.slug for c in db.query(OpsCompany).filter(OpsCompany.id.in_(ids)).all()} if ids else {}
    try:
        res = companies_xlsx.apply_plan([c.model_dump() for c in body.changes], slugs, body.file_name,
                                        _user_label(user), body.model_dump(exclude={"changes", "file_name"}))
    except obl.ObligationError as e:
        raise HTTPException(status_code=e.status, detail=str(e))
    for slug in res.pop("slugs", []):
        sync_one(db, slug)
    return res


@router.get("/ui/bundle.js", name="ops_ui_bundle")
def ui_bundle(user: User = Depends(require_ops_user)):
    """Отдельный бандл фронта модуля: отдаётся только admin (через тот же гейт)."""
    p = Path(get_ops_settings().ops_ui_bundle_path)
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    return Response(
        content=p.read_bytes(), media_type="application/javascript",
        headers={"Cache-Control": "no-store"},
    )


# --- Нейтральная точка для основной сборки: какие доп. разделы показать пользователю.
# Для всех, кроме admin модуля, — пустой список; основная сборка о модуле не знает.
ext_router = APIRouter(prefix="/users", tags=["users"])


@ext_router.get("/me/extensions")
def my_extensions(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    roles = effective_roles(db, user)
    if "admin" not in roles:
        # сотрудник — только экран «Компании» (без «Служебного» и блока в «Настройках»); остальным — ничего
        return [{"key": "ops", "title": "Компании", "path": "/x/ops", "bundle": "/api/ops/ui/bundle.js",
                 "banner": True},
                {"key": "ops-jobs", "title": "Задания", "path": "/x/ops-jobs", "bundle": "/api/ops/ui/bundle.js"},
                ] if "staff" in roles else []
    return [{
        "key": "ops", "title": "Компании", "path": "/x/ops", "bundle": "/api/ops/ui/bundle.js",
        # Бандл умеет рисовать блок для страницы «Настройки» (список admin модуля).
        "settings": True,
        # и полосу «операция ждёт входа в 1С» над любой страницей сайта (этап 1, владелец 17.12.2026)
        "banner": True,
    }, {
        # «Задания»: запуск открытых скиллов без свободного текста и статусы заданий (тот же бандл).
        "key": "ops-jobs", "title": "Задания", "path": "/x/ops-jobs", "bundle": "/api/ops/ui/bundle.js",
    }, {
        # Служебное: синхронизация карточек и импорт отчётов — тот же бандл, вид по basePath.
        "key": "ops-service", "title": "Служебное", "path": "/x/ops-service", "bundle": "/api/ops/ui/bundle.js",
    }]

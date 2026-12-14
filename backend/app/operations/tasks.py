"""Задания на прогон скиллов (ops_tasks) — B-lite, владелец 11.12.2026 (allkey-ops docs/tz-operations-b-lite.md).

Сайт ставит задание, слушатель на компьютере администратора берёт его агентским токеном и выполняет
`/ops-run`; статус и итог возвращаются сюда. Правила как у ops_cabinet_queue: по компании и скиллу
не больше одного незавершённого задания; взятое и не закрытое через 3 ч снова свободно; закрытые
не удаляются.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.operations.models import OpsCompany, OpsSkill, OpsTask
from app.operations.skills import MODES, applies_failures

STATUSES = ("queued", "taken", "running", "waiting_approval", "done", "failed", "cancelled")
FINAL = ("done", "failed", "cancelled")
HELD = ("taken", "running", "waiting_approval")
TAKE_TTL = dt.timedelta(hours=3)   # взятое и не закрытое — снова свободно (слушатель упал)
TEXT_MAX = 2000
INPUT_MAX = 500
AGENT_LABEL = "ops-listener (агент)"


class TaskError(ValueError):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _aware(v: Optional[dt.datetime]) -> Optional[dt.datetime]:
    return v.replace(tzinfo=dt.timezone.utc) if v is not None and v.tzinfo is None else v


def _cut(v: Optional[str], n: int) -> Optional[str]:
    s = (v or "").strip()
    return s[:n] or None


def open_task(db: Session, company_id: int, skill_slug: str) -> Optional[OpsTask]:
    return (db.query(OpsTask)
            .filter(OpsTask.company_id == company_id, OpsTask.skill_slug == skill_slug,
                    OpsTask.status.notin_(FINAL))
            .order_by(OpsTask.id).first())


def staff_max_mode(mode_default: Optional[str]) -> str:
    """Сотруднику — не выше режима манифеста и никогда не execute."""
    m = mode_default if mode_default in MODES else "check"
    return "plan" if m == "execute" else m


def create_task(db: Session, company: OpsCompany, skill: Optional[OpsSkill], inputs: Optional[dict],
                mode: Optional[str], text: Optional[str], by: str, staff: bool) -> Tuple[OpsTask, List[str]]:
    """Серверные проверки раздела 2 ТЗ. Возвращает (задание, предупреждения)."""
    if company is None or not company.active or company.missing_in_repo:
        raise TaskError("компания в архиве или пропала из репозитория — заданий не ставим")
    if skill is None or skill.missing_in_repo:
        raise TaskError("скилла нет", 404)
    if staff and not skill.enabled_for_staff:
        raise TaskError("скилла нет", 404)   # закрытый скилл для сотрудника не существует

    bad = applies_failures(skill.applies_when, company.card_json)
    if bad:
        raise TaskError("скилл не применим к компании: " + "; ".join(bad))

    mode = mode or skill.mode_default or "check"
    if mode not in MODES:
        raise TaskError("режим: " + ", ".join(MODES))
    if staff and MODES.index(mode) > MODES.index(staff_max_mode(skill.mode_default)):
        raise TaskError(f"сотруднику доступен режим не выше {staff_max_mode(skill.mode_default)}", 403)

    spec = {i.get("name"): i for i in ((skill.manifest_json or {}).get("inputs") or []) if isinstance(i, dict)}
    clean = {}
    for k, v in (inputs or {}).items():
        if k not in spec:
            raise TaskError(f"инпута {k} в манифесте нет")
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        clean[k] = v.strip()[:INPUT_MAX] if isinstance(v, str) else v
    missing = [n for n, i in spec.items() if i.get("required") and n not in clean]
    if missing:
        raise TaskError("не заполнены обязательные инпуты: " + ", ".join(missing))
    if text and len(text) > TEXT_MAX:
        raise TaskError(f"текст задания — не длиннее {TEXT_MAX} символов")

    existing = open_task(db, company.id, skill.slug)
    if existing is not None:
        raise TaskError(f"по компании уже есть незавершённое задание этого скилла (#{existing.id})", 409)

    warnings = []
    deps = (skill.manifest_json or {}).get("depends_on") or []
    if deps:
        warnings.append("depends_on: " + ", ".join(map(str, deps)) +
                        " — /ops-run проверит по runs.md, что они пройдены за этот период")

    t = OpsTask(company_id=company.id, created_by=by, source="manual", skill_slug=skill.slug,
                inputs_json=clean, mode=mode, text=_cut(text, TEXT_MAX), run_on="manual",
                status="queued", requested_at=_now())
    db.add(t)
    db.commit()
    db.refresh(t)
    return t, warnings


def is_free(t: OpsTask, now: Optional[dt.datetime] = None) -> bool:
    """Задание можно взять: в очереди и не взято, или взято, но не закрыто дольше 3 ч."""
    now = now or _now()
    if t.status == "queued" and t.taken_at is None:
        return True
    if t.status in ("queued",) + HELD:
        ta = _aware(t.taken_at)
        return ta is not None and now - ta >= TAKE_TTL
    return False


def free_tasks(db: Session) -> List[Tuple[OpsTask, OpsCompany]]:
    now = _now()
    rows = (db.query(OpsTask, OpsCompany).join(OpsCompany, OpsCompany.id == OpsTask.company_id)
            .filter(OpsTask.status.in_(("queued",) + HELD))
            .order_by(OpsTask.requested_at, OpsTask.id).all())
    return [(t, c) for t, c in rows if is_free(t, now)]


def take(db: Session, t: OpsTask, by: str = AGENT_LABEL) -> OpsTask:
    if not is_free(t):
        raise TaskError("задание уже взято или закрыто", 409)
    t.taken_at, t.taken_by, t.status = _now(), by, "taken"
    db.commit()
    db.refresh(t)
    return t


def set_status(db: Session, t: OpsTask, status: str, note: Optional[str] = None) -> OpsTask:
    """running | waiting_approval — по ходу прогона; queued — вернуть в очередь (база занята другой сессией)."""
    if status not in ("running", "waiting_approval", "queued"):
        raise TaskError("статус: running, waiting_approval или queued")
    if t.status not in HELD:
        raise TaskError("задание не в работе", 409)
    if status == "queued":
        t.status, t.taken_at, t.taken_by, t.started_at = "queued", None, None, None
    else:
        if status == "running" and t.started_at is None:
            t.started_at = _now()
        t.status = status
        t.taken_at = _now()   # отметка жизни: TTL 3 ч считается от последнего сигнала слушателя
    t.status_note = _cut(note, 500)
    db.commit()
    db.refresh(t)
    return t


def set_result(db: Session, t: OpsTask, status: str, **f) -> OpsTask:
    if status not in ("done", "failed"):
        raise TaskError("итог: done или failed")
    if t.status not in HELD:
        raise TaskError("задание не в работе", 409)
    t.status, t.finished_at = status, _now()
    t.result_summary = _cut(f.get("result_summary"), 2000)
    t.journal_ref = _cut(f.get("journal_ref"), 500)
    t.docs_created_json = f.get("docs_created")
    t.tokens_in, t.tokens_out = f.get("tokens_in"), f.get("tokens_out")
    t.cost_usd, t.plan_edits = f.get("cost_usd"), f.get("plan_edits")
    t.error = _cut(f.get("error"), 2000)
    db.commit()
    db.refresh(t)
    return t


def cancel(db: Session, t: OpsTask, by: str, is_admin: bool) -> OpsTask:
    if not is_admin and t.created_by != by:
        raise TaskError("отменить может автор задания или администратор", 403)
    if t.status != "queued" or t.taken_at is not None:
        raise TaskError("отменить можно только задание в очереди, ещё не взятое", 409)
    t.status, t.finished_at, t.error = "cancelled", _now(), None
    t.result_summary = f"отменено: {by}"
    db.commit()
    db.refresh(t)
    return t


ADMIN_ONLY_FIELDS = ("journal_ref", "tokens_in", "tokens_out", "cost_usd")

_PERIOD_RE = re.compile(r"[Пп]ериод[:\s]+(\d{2}\.\d{2}(?:\.\d{4})?\s*[–—-]\s*\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}(?:-\d{2})?(?:\s*[–—.]+\s*\d{4}-\d{2}-\d{2})?)")


def period_label(t: OpsTask) -> Tuple[Optional[str], bool]:
    """Период задания для таблицы: из инпута, иначе — тот, что определил агент (владелец 14.12.2026: период
    необязателен, агент пишет его в начало result_summary / в status_note «период ДД.ММ–ДД.ММ»).
    Возвращает (период, определён_агентом)."""
    inp = t.inputs_json or {}
    if inp.get("period"):
        return str(inp["period"]), False
    for src in (t.result_summary, t.status_note):
        m = _PERIOD_RE.search(src or "")
        if m:
            return m.group(1).strip(), True
    if inp.get("start_date"):          # bank-align: «Начать с даты», конец определит агент
        return "с " + str(inp["start_date"]), False
    return None, False


def task_dict(t: OpsTask, c: Optional[OpsCompany] = None, admin: bool = True) -> dict:
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    d = {
        "id": t.id, "company_id": t.company_id, "created_by": t.created_by, "source": t.source,
        "skill_slug": t.skill_slug, "inputs": t.inputs_json or {}, "mode": t.mode, "text": t.text,
        "run_on": t.run_on, "status": t.status, "status_note": t.status_note,
        "taken_at": iso(t.taken_at), "taken_by": t.taken_by, "requested_at": iso(t.requested_at),
        "started_at": iso(t.started_at), "finished_at": iso(t.finished_at),
        "result_summary": t.result_summary, "journal_ref": t.journal_ref, "docs_created": t.docs_created_json,
        "tokens_in": t.tokens_in, "tokens_out": t.tokens_out, "cost_usd": t.cost_usd,
        "plan_edits": t.plan_edits, "error": t.error,
    }
    d["period"], d["period_by_agent"] = period_label(t)
    if not admin:
        for k in ADMIN_ONLY_FIELDS:
            d.pop(k, None)
    if c is not None:
        d |= {"slug": c.slug, "name": c.name, "bin": c.bin}
    return d


def company_tasks(db: Session, company_id: int) -> List[OpsTask]:
    return (db.query(OpsTask).filter(OpsTask.company_id == company_id)
            .order_by(OpsTask.requested_at.desc(), OpsTask.id.desc()).all())


def all_tasks(db: Session, statuses: Optional[Iterable[str]] = None, limit: int = 500
              ) -> List[Tuple[OpsTask, OpsCompany]]:
    """Очередь по всем компаниям для «Служебного» (admin): новые сверху."""
    q = db.query(OpsTask, OpsCompany).join(OpsCompany, OpsCompany.id == OpsTask.company_id)
    if statuses:
        q = q.filter(OpsTask.status.in_(tuple(statuses)))
    return q.order_by(OpsTask.requested_at.desc(), OpsTask.id.desc()).limit(limit).all()


def all_open(db: Session, statuses: Iterable[str] = ("queued",) + HELD) -> List[Tuple[OpsTask, OpsCompany]]:
    return (db.query(OpsTask, OpsCompany).join(OpsCompany, OpsCompany.id == OpsTask.company_id)
            .filter(OpsTask.status.in_(tuple(statuses)))
            .order_by(OpsTask.requested_at, OpsTask.id).all())

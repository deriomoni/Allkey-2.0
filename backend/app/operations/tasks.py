"""Задания на прогон скиллов (ops_tasks) — B-lite, владелец 11.12.2026 (allkey-ops docs/tz-operations-b-lite.md).

Сайт ставит задание, слушатель на компьютере администратора берёт его агентским токеном и выполняет
`/ops-run`; статус и итог возвращаются сюда. Правила как у ops_cabinet_queue: по компании и скиллу
не больше одного незавершённого задания; взятое и не закрытое через 3 ч снова свободно; закрытые
не удаляются.

Вход в 1С человеком (allkey-ops docs/tz-ops-browser-sessions.md, этап 1, владелец 17.12.2026). Задание скилла
с `needs: 1c` по компании с адресом базы: слушатель открывает вкладку 1С в своей группе Chrome (вкладку, открытую
сайтом, расширение не видит, а сессия 1С живёт во вкладке входа), человек входит в ней и жмёт «Готово».
Агент получает задание только после «Готово» (login_done) — пока awaiting_login, его нет в /agent/tasks, и
страницу 1С агент не читает. Логин и пароль сюда не передаются. Одна активная операция на базу 1С,
следующая ждёт в queued. Ожидание входа — 15 минут, потом expired. Сроки считаются лениво (`tick`) при
чтении очереди — отдельного планировщика нет.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Iterable, List, Optional, Tuple

from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from app.operations.models import OpsCompany, OpsSkill, OpsTask
from app.operations.skills import MODES, applies_failures

STATUSES = ("queued", "awaiting_login", "login_done", "taken", "running", "waiting_approval",
            "done", "failed", "cancelled", "expired")
FINAL = ("done", "failed", "cancelled", "expired")
HELD = ("taken", "running", "waiting_approval")
LOGIN_WAIT = ("awaiting_login", "login_done")
BASE_ACTIVE = LOGIN_WAIT + HELD           # занимают базу 1С
LOGIN_TTL = dt.timedelta(minutes=15)       # ожидание «Готово» после открытия вкладки
BANNER_KEEP = dt.timedelta(hours=24)       # итог на баннере, пока не закрыли, но не дольше суток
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


_LOCALE_SEG = re.compile(r"^[a-z]{2}(_[A-Z]{2})?$")


def onec_base_key(url: Optional[str]) -> Optional[str]:
    """Ключ базы 1С: хост + путь до сегмента языка (`/ru_RU/`). Одна активная операция на ключ."""
    if not url or not str(url).strip():
        return None
    u = urlsplit(str(url).strip())
    host = (u.hostname or "").lower()
    if not host:
        return None
    segs = []
    for seg in u.path.split("/"):
        if not seg:
            continue
        if _LOCALE_SEG.match(seg):
            break
        segs.append(seg.lower())
    return host + ("/" + "/".join(segs) if segs else "")


def needs_login(company: OpsCompany, skill: OpsSkill) -> bool:
    """Задание идёт через вход человеком: скиллу нужна 1С и у компании есть адрес базы."""
    return "1c" in (skill.needs or []) and onec_base_key(company.onec_url) is not None


def base_holder(db: Session, base: Optional[str], exclude_id: Optional[int] = None) -> Optional[OpsTask]:
    """Задание, которое сейчас занимает базу 1С (ждёт входа, ждёт агента или в работе)."""
    if not base:
        return None
    q = db.query(OpsTask).filter(OpsTask.onec_base == base, OpsTask.status.in_(BASE_ACTIVE))
    if exclude_id is not None:
        q = q.filter(OpsTask.id != exclude_id)
    return q.order_by(OpsTask.id).first()


def _start_login_wait(t: OpsTask, note: Optional[str] = None) -> None:
    """Ждём входа. tab_opened_at не сбрасывается: вкладка слушателя по этой базе остаётся открытой."""
    t.status, t.login_deadline = "awaiting_login", _now() + LOGIN_TTL
    t.login_done_at = t.login_done_by = None
    t.taken_at = t.taken_by = None
    t.status_note = note


def tick(db: Session) -> int:
    """Ленивые сроки входа: awaiting_login дольше 15 мин → expired; база освободилась → следующее в очереди
    этой базы ждёт входа. Возвращает число изменённых заданий."""
    now, changed = _now(), 0
    for t in db.query(OpsTask).filter(OpsTask.status == "awaiting_login", OpsTask.login_flow.is_(True)).all():
        dl = _aware(t.login_deadline)
        if dl is not None and now >= dl:
            t.status, t.finished_at = "expired", now
            t.status_note = "вход в 1С не отмечен за 15 минут"
            changed += 1
    if changed:
        db.flush()
    waiting = (db.query(OpsTask).filter(OpsTask.status == "queued", OpsTask.login_flow.is_(True))
               .order_by(OpsTask.requested_at, OpsTask.id).all())
    for t in waiting:
        if base_holder(db, t.onec_base, exclude_id=t.id) is None:
            _start_login_wait(t, "база 1С освободилась — войдите и нажмите «Готово»")
            db.flush()
            changed += 1
    if changed:
        db.commit()
    return changed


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
    if needs_login(company, skill):
        tick(db)
        t.login_flow, t.onec_base = True, onec_base_key(company.onec_url)
        holder = base_holder(db, t.onec_base)
        if holder is None:
            _start_login_wait(t)
        else:
            t.status_note = f"база 1С занята операцией #{holder.id} — встанет в работу после неё"
    db.add(t)
    db.commit()
    db.refresh(t)
    return t, warnings


def is_free(t: OpsTask, now: Optional[dt.datetime] = None) -> bool:
    """Задание можно взять: в очереди и не взято, или взято, но не закрыто дольше 3 ч.
    Задание со входом человеком — только после «Готово» (login_done); пока ждёт входа, агенту его нет."""
    now = now or _now()
    if t.login_flow:
        if t.run_on == "server":
            return False          # серверный браузер: задание берёт воркер browserd, не слушатель этапа 1
        if t.status == "login_done" and t.taken_at is None:
            return True
        if t.status in HELD:
            ta = _aware(t.taken_at)
            return ta is not None and now - ta >= TAKE_TTL
        return False
    if t.status == "queued" and t.taken_at is None:
        return True
    if t.status in ("queued",) + HELD:
        ta = _aware(t.taken_at)
        return ta is not None and now - ta >= TAKE_TTL
    return False


def free_tasks(db: Session) -> List[Tuple[OpsTask, OpsCompany]]:
    tick(db)
    now = _now()
    rows = (db.query(OpsTask, OpsCompany).join(OpsCompany, OpsCompany.id == OpsTask.company_id)
            .filter(OpsTask.status.in_(("queued", "login_done") + HELD))
            .order_by(OpsTask.requested_at, OpsTask.id).all())
    return [(t, c) for t, c in rows if is_free(t, now)]


def take(db: Session, t: OpsTask, by: str = AGENT_LABEL, worker: bool = False) -> OpsTask:
    """worker=True — воркер серверного браузера берёт своё задание после «Готово» (слушателю оно не отдаётся)."""
    own = worker and t.run_on == "server" and t.status == "login_done" and t.taken_at is None
    if not own and not is_free(t):
        raise TaskError("задание уже взято или закрыто", 409)
    t.taken_at, t.taken_by, t.status = _now(), by, "taken"
    db.commit()
    db.refresh(t)
    return t


def set_status(db: Session, t: OpsTask, status: str, note: Optional[str] = None) -> OpsTask:
    """running | waiting_approval — по ходу прогона; queued — вернуть в очередь (база занята другой сессией);
    awaiting_login — во вкладке экран входа в 1С (вход не обнаружен или сессия 1С истекла посреди прогона):
    агент останавливается, человек входит снова и жмёт «Готово»."""
    if status not in ("running", "waiting_approval", "queued", "awaiting_login"):
        raise TaskError("статус: running, waiting_approval, queued или awaiting_login")
    if t.status not in HELD:
        raise TaskError("задание не в работе", 409)
    if status == "awaiting_login":
        if not t.login_flow:
            raise TaskError("задание без входа человеком", 409)
        _start_login_wait(t, _cut(note, 500) or "вход в 1С не обнаружен — войдите и нажмите «Готово»")
        db.commit()
        db.refresh(t)
        return t
    if status == "queued":
        t.status, t.taken_at, t.taken_by, t.started_at = "queued", None, None, None
    else:
        if status == "running" and t.started_at is None:
            t.started_at = _now()
        if status == "waiting_approval" and t.status != "waiting_approval":
            t.approved_at = t.approved_by = None   # новый [стоп] — нужно новое «Подтвердить»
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


def _author_or_admin(t: OpsTask, by: str, is_admin: bool, what: str) -> None:
    if not is_admin and t.created_by != by:
        raise TaskError(f"{what} может автор задания или администратор", 403)


def cancel(db: Session, t: OpsTask, by: str, is_admin: bool) -> OpsTask:
    """Автор или администратор — пока агент не взял задание (в очереди, ждёт входа, ждёт агента).
    Взятое не отменяется: остановка прогона посреди работы в 1С — этап 2 (воркер с «Пауза»)."""
    _author_or_admin(t, by, is_admin, "отменить")
    if t.status not in ("queued",) + LOGIN_WAIT or t.taken_at is not None:
        raise TaskError("отменить можно только задание, которое агент ещё не взял", 409)
    t.status, t.finished_at, t.error = "cancelled", _now(), None
    t.result_summary = f"отменено: {by}"
    db.commit()
    tick(db)
    db.refresh(t)
    return t


def login_done(db: Session, t: OpsTask, by: str, is_admin: bool) -> OpsTask:
    """«Готово» на баннере: человек вошёл в 1С. Агент подхватит задание и сам проверит, что вход есть."""
    _author_or_admin(t, by, is_admin, "отметить вход")
    tick(db)
    db.refresh(t)
    if t.status == "expired":
        raise TaskError("время ожидания входа истекло — запустите операцию заново", 409)
    if t.status != "awaiting_login":
        raise TaskError("задание не ждёт входа", 409)
    t.status, t.login_done_at, t.login_done_by, t.status_note = "login_done", _now(), by, None
    db.commit()
    db.refresh(t)
    return t


def login_waiting(db: Session) -> List[Tuple[OpsTask, OpsCompany]]:
    """Слушателю: задания, ждущие входа, — чтобы открыть вкладку базы в своей группе. Страницу он не читает."""
    tick(db)
    return (db.query(OpsTask, OpsCompany).join(OpsCompany, OpsCompany.id == OpsTask.company_id)
            .filter(OpsTask.status == "awaiting_login", OpsTask.login_flow.is_(True), OpsTask.run_on != "server")
            .order_by(OpsTask.requested_at, OpsTask.id).all())


def tab_opened(db: Session, t: OpsTask) -> OpsTask:
    """Слушатель открыл (или нашёл) вкладку базы на форме входа. С этого момента — 15 минут на вход."""
    if t.status != "awaiting_login":
        raise TaskError("задание не ждёт входа", 409)
    t.tab_opened_at, t.login_deadline = _now(), _now() + LOGIN_TTL
    db.commit()
    db.refresh(t)
    return t


def approve(db: Session, t: OpsTask, by: str, is_admin: bool) -> OpsTask:
    """«Подтвердить» на [стоп]: агент продолжит необратимые шаги, только если их разрешает манифест скилла."""
    _author_or_admin(t, by, is_admin, "подтвердить")
    if t.status != "waiting_approval":
        raise TaskError("задание не ждёт подтверждения", 409)
    t.approved_at, t.approved_by = _now(), by
    db.commit()
    db.refresh(t)
    return t


def dismiss_banner(db: Session, t: OpsTask, by: str, is_admin: bool) -> OpsTask:
    _author_or_admin(t, by, is_admin, "закрыть")
    if t.status not in FINAL:
        raise TaskError("операция ещё не завершена", 409)
    t.banner_dismissed_at = _now()
    db.commit()
    db.refresh(t)
    return t


def my_banners(db: Session, email: str) -> List[Tuple[OpsTask, OpsCompany]]:
    """Баннер автора: его операции со входом человеком — незавершённые и итоги последних суток, пока не закрыл."""
    tick(db)
    since = _now() - BANNER_KEEP
    rows = (db.query(OpsTask, OpsCompany).join(OpsCompany, OpsCompany.id == OpsTask.company_id)
            .filter(OpsTask.created_by == email, OpsTask.login_flow.is_(True))
            .order_by(OpsTask.requested_at, OpsTask.id).all())
    out = []
    for t, c in rows:
        if t.status not in FINAL:
            out.append((t, c))
        elif t.banner_dismissed_at is None and (_aware(t.finished_at) or since) >= since:
            out.append((t, c))
    return out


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
    d |= {"login_flow": bool(t.login_flow), "login_deadline": iso(t.login_deadline),
          "tab_opened_at": iso(t.tab_opened_at),
          "login_done_at": iso(t.login_done_at), "approved_at": iso(t.approved_at), "approved_by": t.approved_by}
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

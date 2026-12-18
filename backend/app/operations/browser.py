"""Этап 2: серверный браузер (allkey-ops docs/tz-ops-browser-sessions.md).

Сотрудник открывает только сайт. На операцию — свой контейнер Chromium с веб-трансляцией экрана (сервис browserd,
docker-compose.browser.yml); экран встроен в страницу сайта (iframe через api.allkey.kz/browser/ по одноразовому
токену). Человек входит в 1С в этом браузере и жмёт «Готово» — только тогда browserd запускает агента-воркера
в сетевом пространстве того же контейнера (CDP на localhost). Пока awaiting_login, воркера нет — у агента нет
соединения с браузером. После операции контейнер и профиль (куки) удаляются.

Источник правды о статусе — ops_tasks (баннер, таблицы); ops_browser_sessions — жизнь контейнера. Сроки и
синхронизация с browserd — лениво (`tick_browser`) при чтении баннера и очереди; browserd сам гасит контейнеры
старше предельного срока, даже если бэкенд молчит.

Выключено, пока OPS_BROWSER_ENABLED не true: задания идут по этапу 1 (Chrome администратора).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.request
from typing import List, Optional
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from app.operations import tasks as ot
from app.operations.config import get_ops_settings
from app.operations.models import OpsBrowserSession, OpsCompany, OpsSkill, OpsTask

LIVE = ("created", "browser_starting", "awaiting_login", "login_done", "running")
FINAL = ("finished", "failed", "expired")
# Платформы с ЭЦП: ключ лежит на компьютере человека — серверный браузер их не поддерживает (только этап 1).
EDS_NEEDS = {"knp", "esf", "stat", "eds", "cabinet"}
VIEW_TTL = 120          # секунд живёт ссылка на экран до первого открытия


class BrowserError(RuntimeError):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _aware(v):
    return v.replace(tzinfo=dt.timezone.utc) if v is not None and v.tzinfo is None else v


def _secret() -> bytes:
    s = get_ops_settings().ops_browserd_token
    v = s.get_secret_value() if s else ""
    if len(v) < 32:
        raise BrowserError("OPS_BROWSERD_TOKEN не задан")
    return v.encode("utf-8")


def enabled() -> bool:
    st = get_ops_settings()
    tok = st.ops_browserd_token.get_secret_value() if st.ops_browserd_token else ""
    return bool(st.ops_browser_enabled and len(tok) >= 32)


def auth_mode(skill: Optional[OpsSkill]) -> str:
    """server_browser | local_chrome. Явное поле манифеста `auth_mode` важнее; иначе по needs (ЭЦП → local_chrome)."""
    if skill is None:
        return "local_chrome"
    m = (skill.manifest_json or {}).get("auth_mode")
    if m in ("server_browser", "local_chrome"):
        return m
    return "local_chrome" if EDS_NEEDS & set(skill.needs or []) else "server_browser"


def runs_on_server(company: OpsCompany, skill: Optional[OpsSkill], staff: bool = False) -> bool:
    """Задание идёт в серверном браузере: включено, облачная 1С («Запуск: на сервере»), платформы без ЭЦП.
    Сотрудник при OPS_BROWSER_STAFF — по всем таким компаниям; остальные — только компании из OPS_BROWSER_ONLY
    (пусто — все)."""
    st = get_ops_settings()
    only = {x.strip() for x in (st.ops_browser_only or "").split(",") if x.strip()}
    if only and company.slug not in only and not (staff and st.ops_browser_staff):
        return False
    skip = {x.strip().lower() for x in (st.ops_browser_skip_hosts or "").split(",") if x.strip()}
    if skip and (urlsplit(company.onec_url or "").hostname or "").lower() in skip:
        return False
    return enabled() and (company.run_on or "") == "server" and auth_mode(skill) == "server_browser"


def allow_hosts(company: OpsCompany, skill: Optional[OpsSkill]) -> List[str]:
    """Белый список браузера: хост базы 1С и платформы, разрешённые манифестом (`allow_hosts`)."""
    hosts = []
    h = urlsplit(company.onec_url or "").hostname
    if h:
        hosts.append(h.lower())
    for x in ((skill.manifest_json or {}).get("allow_hosts") or []) if skill else []:
        x = str(x).strip().lower()
        if x and x not in hosts:
            hosts.append(x)
    return hosts


# --- токены -----------------------------------------------------------------------------------------------

def _sign(msg: str) -> str:
    return hmac.new(_secret(), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def worker_token(task_id: int) -> str:
    """Токен воркера одного задания: открывает только /worker/tasks/<этот id>/…"""
    return _sign(f"worker:{task_id}")


def worker_token_ok(task_id: int, token: Optional[str]) -> bool:
    try:
        return bool(token) and hmac.compare_digest(token, worker_token(task_id))
    except BrowserError:
        return False


def view_token(session_id: int, user_id: int, mode: str) -> str:
    """Одноразовая ссылка на экран: browserd проверяет подпись и срок, nonce — один раз, дальше — cookie сессии."""
    exp = int(time.time()) + VIEW_TTL
    nonce = secrets.token_hex(8)
    body = f"{session_id}.{user_id}.{mode}.{exp}.{nonce}"
    return body + "." + _sign("view:" + body)


# --- browserd ---------------------------------------------------------------------------------------------

class BrowserdClient:
    def __init__(self, base: Optional[str] = None):
        self.base = (base or get_ops_settings().ops_browserd_url).rstrip("/")

    def _call(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "X-Browserd-Token": _secret().decode("utf-8"), "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            raise BrowserError(f"browserd {e.code}") from None
        except Exception as e:  # сеть
            raise BrowserError(f"browserd недоступен: {type(e).__name__}") from None

    def start(self, sid: int, url: str, hosts: List[str]) -> dict:
        return self._call("POST", "/sessions", {"id": sid, "url": url, "allow_hosts": hosts})

    def status(self, sid: int) -> dict:
        return self._call("GET", f"/sessions/{sid}")

    def start_worker(self, sid: int, task_id: int, token: str) -> dict:
        return self._call("POST", f"/sessions/{sid}/worker", {"task_id": task_id, "worker_token": token})

    def stop_worker(self, sid: int) -> dict:
        return self._call("DELETE", f"/sessions/{sid}/worker")

    def stop(self, sid: int) -> dict:
        return self._call("DELETE", f"/sessions/{sid}")


# --- жизнь сессии ---------------------------------------------------------------------------------------

def live_session(db: Session, task_id: int) -> Optional[OpsBrowserSession]:
    return (db.query(OpsBrowserSession)
            .filter(OpsBrowserSession.task_id == task_id, OpsBrowserSession.state.in_(LIVE))
            .order_by(OpsBrowserSession.id.desc()).first())


def last_session(db: Session, task_id: int) -> Optional[OpsBrowserSession]:
    return (db.query(OpsBrowserSession).filter(OpsBrowserSession.task_id == task_id)
            .order_by(OpsBrowserSession.id.desc()).first())


def live_count(db: Session) -> int:
    return db.query(OpsBrowserSession).filter(OpsBrowserSession.state.in_(LIVE)).count()


def staff_runs_today(db: Session, email: str) -> int:
    since = _now() - dt.timedelta(hours=24)
    return (db.query(OpsTask).filter(OpsTask.created_by == email, OpsTask.run_on == "server",
                                     OpsTask.requested_at >= since).count())


def after_create(db: Session, t: OpsTask, company: OpsCompany, skill: Optional[OpsSkill], staff: bool,
                 client: Optional[BrowserdClient] = None) -> None:
    """Задание со входом в 1С ушло в серверный браузер: отметить run_on=server и, если есть свободный браузер,
    запустить его. Лимит запусков сотрудника в сутки — до старта браузера."""
    if not t.login_flow or not runs_on_server(company, skill, staff):
        return
    if staff and staff_runs_today(db, t.created_by or "") >= get_ops_settings().ops_staff_runs_per_day:
        t.status, t.finished_at = "failed", _now()
        t.error = f"лимит запусков на сотрудника в сутки ({get_ops_settings().ops_staff_runs_per_day}) исчерпан"
        db.commit()
        ot.tick(db)
        return
    t.run_on = "server"
    db.commit()
    tick_browser(db, client)


def _close(db: Session, s: OpsBrowserSession, state: str, client: BrowserdClient, error: Optional[str] = None):
    s.state, s.finished_at = state, s.finished_at or _now()
    if error:
        s.error = error[:2000]
    try:
        client.stop(s.id)
        s.state, s.destroyed_at = "destroyed", _now()
    except BrowserError as e:   # browserd всё равно погасит контейнер по предельному сроку
        s.error = ((s.error or "") + f"; не удалён: {e}")[:2000]


def tick_browser(db: Session, client: Optional[BrowserdClient] = None) -> int:
    """Синхронизация заданий run_on=server с контейнерами. Возвращает число изменений."""
    if not enabled():
        return 0
    client = client or BrowserdClient()
    st = get_ops_settings()
    now, changed = _now(), 0
    ot.tick(db)

    for s in db.query(OpsBrowserSession).filter(OpsBrowserSession.state.in_(LIVE)).all():
        t = db.get(OpsTask, s.task_id)
        started = _aware(s.started_at) or _aware(s.created_at) or now
        idle_from = _aware(s.last_activity_at) or started
        if t is None or t.status in ot.FINAL:
            _close(db, s, {"done": "finished", "expired": "expired"}.get(t.status if t else "", "failed"), client)
        elif now - started >= dt.timedelta(minutes=st.ops_browser_session_max_min):
            _close(db, s, "expired", client, "предельный срок сессии")
            t.status, t.finished_at = "failed", now
            t.error = f"сессия браузера дольше {st.ops_browser_session_max_min} минут"
        elif s.state in ("awaiting_login", "running") and now - idle_from >= dt.timedelta(minutes=st.ops_browser_idle_min):
            _close(db, s, "expired", client, "простой")
            t.status, t.finished_at = ("expired" if t.status == "awaiting_login" else "failed"), now
            t.error = f"нет активности {st.ops_browser_idle_min} минут"
        elif s.state == "browser_starting":
            try:
                ready = bool(client.status(s.id).get("ready"))
            except BrowserError as e:
                ready, s.error = False, str(e)
            if ready:
                s.state, s.last_activity_at = "awaiting_login", now
                if t.status == "awaiting_login":
                    t.tab_opened_at, t.login_deadline = now, now + ot.LOGIN_TTL
        else:
            continue
        changed += 1
    db.commit()

    # задания, ждущие входа, без живого браузера → запустить, пока есть места
    waiting = (db.query(OpsTask).filter(OpsTask.run_on == "server", OpsTask.status == "awaiting_login")
               .order_by(OpsTask.requested_at, OpsTask.id).all())
    for t in waiting:
        if live_session(db, t.id) is not None:
            continue
        if live_count(db) >= st.ops_browser_max_sessions:
            t.status_note = "ждём свободный серверный браузер"
            db.commit()
            continue
        c = db.get(OpsCompany, t.company_id)
        sk = db.query(OpsSkill).filter(OpsSkill.slug == t.skill_slug).first()
        s = OpsBrowserSession(task_id=t.id, state="browser_starting", started_at=now)
        db.add(s)
        db.commit()
        try:
            client.start(s.id, c.onec_url, allow_hosts(c, sk))
            t.status_note = None
        except BrowserError as e:
            s.state, s.error, s.finished_at = "failed", str(e), now
            t.status, t.finished_at, t.error = "failed", now, f"браузер не запустился: {e}"
        db.commit()
        changed += 1
    return changed


def on_login_done(db: Session, t: OpsTask, client: Optional[BrowserdClient] = None) -> None:
    """«Готово» в серверном браузере → browserd запускает воркера (CDP только теперь)."""
    if t.run_on != "server":
        return
    client = client or BrowserdClient()
    s = live_session(db, t.id)
    if s is None or s.state != "awaiting_login":
        return
    try:
        client.start_worker(s.id, t.id, worker_token(t.id))
        s.state, s.last_activity_at = "login_done", _now()
    except BrowserError as e:
        s.error = str(e)
        t.status_note = "агент не запустился — нажмите «Готово» ещё раз"
        t.status, t.login_done_at = "awaiting_login", None
    db.commit()


def back_to_login(db: Session, t: OpsTask, client: Optional[BrowserdClient] = None) -> None:
    """Агент увидел экран входа (сессия 1С истекла): отключить воркера — у агента снова нет браузера."""
    s = live_session(db, t.id)
    if s is None:
        return
    try:
        (client or BrowserdClient()).stop_worker(s.id)
    except BrowserError as e:
        s.error = str(e)
    s.state, s.control, s.last_activity_at = "awaiting_login", "agent", _now()
    db.commit()


def set_control(db: Session, t: OpsTask, control: str) -> OpsBrowserSession:
    """«Пауза» / «Забрать управление» / «Вернуть агенту». Воркер читает control на каждом шаге."""
    if control not in ("agent", "paused", "human"):
        raise ot.TaskError("управление: agent, paused или human")
    s = live_session(db, t.id)
    if s is None or s.state != "running":
        raise ot.TaskError("агент сейчас не работает в браузере", 409)
    s.control, s.last_activity_at = control, _now()
    db.commit()
    return s


def touch(db: Session, t: OpsTask) -> None:
    s = live_session(db, t.id)
    if s is not None:
        s.last_activity_at = _now()
        db.commit()


def session_dict(s: Optional[OpsBrowserSession]) -> Optional[dict]:
    if s is None:
        return None
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    return {"id": s.id, "state": s.state, "control": s.control, "started_at": iso(s.started_at),
            "finished_at": iso(s.finished_at), "destroyed_at": iso(s.destroyed_at)}

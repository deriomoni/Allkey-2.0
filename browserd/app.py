"""browserd — серверные браузеры для операций (этап 2, allkey-ops docs/tz-ops-browser-sessions.md).

На операцию — свой контейнер Chromium с веб-трансляцией экрана (Selkies, образ linuxserver/chromium) во внутренней
сети, без опубликованных портов. Профиль и куки — в tmpfs контейнера: удаляются вместе с ним.

* API для бэкенда allkey (заголовок X-Browserd-Token, общий секрет OPS_BROWSERD_TOKEN):
  POST /sessions, GET /sessions/{id}, POST|DELETE /sessions/{id}/worker, DELETE /sessions/{id}, GET /stats.
* Экран для iframe: /browser/s/{id}/… (nginx api.allkey.kz/browser/ → сюда). Вход — по одноразовой ссылке,
  подписанной бэкендом (?t=…), дальше — cookie этой сессии. В режиме watch ввод с клавиатуры и мыши
  до браузера не доходит: прокси входит в Selkies по паролю «только просмотр» (роль viewer — сервер Selkies сам
  не принимает клавиатуру, мышь, буфер обмена и файлы), в режиме input — по паролю управления. Пароли
  выводятся из общего секрета и случайной соли контейнера, человеку и агенту не выдаются.
* Воркер (агент) запускается ТОЛЬКО по POST /sessions/{id}/worker — после «Готово». Он в сетевом пространстве
  контейнера браузера и видит CDP на localhost:9222; до этого соединения с браузером у агента нет.
* Сторож: контейнеры старше SESSION_MAX_MIN (+5 мин) удаляются, даже если бэкенд молчит; журналы и скриншоты
  в DATA_DIR старше RETENTION_DAYS — удаляются. На Google Диск отсюда ничего не уходит.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import docker
import httpx
import websockets
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import Response

TOKEN = os.environ.get("BROWSERD_TOKEN", "")
IMAGE = os.environ.get("BROWSER_IMAGE", "lscr.io/linuxserver/chromium:latest")
WORKER_IMAGE = os.environ.get("WORKER_IMAGE", "allkey-agent-worker:latest")
NETWORK = os.environ.get("OPSB_NETWORK", "opsb-net")
MAX_SESSIONS = int(os.environ.get("MAX_SESSIONS", "1"))
SESSION_MAX_MIN = int(os.environ.get("SESSION_MAX_MIN", "60"))
MEM_LIMIT = os.environ.get("BROWSER_MEM_LIMIT", "1g")
WORKER_MEM_LIMIT = os.environ.get("WORKER_MEM_LIMIT", "1500m")     # Claude Code + Playwright MCP
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))          # том хоста: журналы, скриншоты, загрузки сессий
HOST_DATA_DIR = os.environ.get("HOST_DATA_DIR", "/var/lib/ops-browser")   # тот же том — путь на хосте для -v
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "30"))
BACKEND_API = os.environ.get("BACKEND_API", "http://backend:8000/api/ops")
WORKER_ENV_FILE = os.environ.get("WORKER_ENV_FILE", "/run/worker.env")   # ANTHROPIC_API_KEY — только здесь
OPS_REPO_HOST = os.environ.get("OPS_REPO_HOST", "/root/arty-ops-agent")   # клон allkey-ops (main) для агента, rw
GIT_KEY_DIR = os.environ.get("GIT_KEY_DIR", "/root/arty-ops-agent-ssh")      # ключ push в allkey-ops + known_hosts
GDRIVE_SA_FILE = os.environ.get("GDRIVE_SA_FILE", "/root/ops-gdrive/sa.json")  # служебная учётная запись Google (Диск)
GDRIVE_SA_SEEN = os.environ.get("GDRIVE_SA_SEEN", "/hostroot/ops-gdrive/sa.json")  # тот же файл, видимый browserd
# Хосты 1С, которые не пускают IP сервера (18.12.2026: host1c.kz), — через Cloudflare WARP на хосте
# (warp-cli в режиме proxy, 127.0.0.1:40000, ретранслятор opsb-warp-relay → 172.19.0.1:40001, только opsb-net).
# Остальное — напрямую. Соединение с 1С остаётся TLS: посредник видит только имя хоста.
PROXY_HOSTS = [h.strip().lower() for h in os.environ.get("OPSB_PROXY_HOSTS", "").split(",") if h.strip()]
PROXY = os.environ.get("OPSB_PROXY", "")                      # например «SOCKS5 172.19.0.1:40001»
COOKIE_TTL = SESSION_MAX_MIN * 60

app = FastAPI(title="browserd", docs_url=None, redoc_url=None, openapi_url=None)
dk = docker.from_env()
_used_nonces: dict[str, float] = {}


def _name(sid: int) -> str:
    return f"opsb-{int(sid)}"


def _wname(sid: int) -> str:
    return f"opsb-{int(sid)}-worker"


def _check(request: Request):
    got = request.headers.get("x-browserd-token") or ""
    if len(TOKEN) < 32 or not hmac.compare_digest(got, TOKEN):
        raise HTTPException(status_code=404)


def _sign(msg: str) -> str:
    return hmac.new(TOKEN.encode(), msg.encode(), hashlib.sha256).hexdigest()


AUTH_USER = "opsb"


def _passwords(labels: dict) -> tuple[str, str]:
    """(управление, просмотр) для контейнера: HMAC от общего секрета и соли из метки — хранить не нужно."""
    salt, sid = labels.get("opsb.salt", ""), labels.get("opsb.id", "")
    return _sign(f"pw:input:{sid}:{salt}")[:40], _sign(f"pw:watch:{sid}:{salt}")[:40]


def _auth_header(c, mode: str) -> str:
    ctl, view = _passwords(c.labels or {})
    pw = ctl if mode == "input" else view
    return "Basic " + base64.b64encode(f"{AUTH_USER}:{pw}".encode()).decode()


def _own(*paths: Path) -> None:
    """Каталоги сессии — пользователю 1000: под ним работают Chromium (загрузки) и воркер (журнал, скриншоты)."""
    for p in paths:
        try:
            os.chown(p, 1000, 1000)
        except OSError:
            pass


def _get(name: str):
    try:
        return dk.containers.get(name)
    except docker.errors.NotFound:
        return None


def _live() -> list:
    return dk.containers.list(filters={"label": "opsb.role=browser"})


def _session_dir(sid: int) -> Path:
    return DATA_DIR / f"s{int(sid)}"


# --- API для бэкенда ---------------------------------------------------------------------------------------

def _base_url(url: str) -> str:
    """Адрес веб-публикации 1С — со слешем в конце: buh.uchet.kz без него отвечает 404 (host1c.kz перенаправляет)."""
    p = urlsplit(url)
    if p.path and not p.path.endswith("/") and not p.query and "." not in p.path.rsplit("/", 1)[-1]:
        return urlunsplit((p.scheme, p.netloc, p.path + "/", "", p.fragment))
    return url


@app.post("/sessions")
async def create(request: Request):
    _check(request)
    b = await request.json()
    sid, url, hosts = int(b["id"]), _base_url(str(b["url"])), [str(h) for h in b.get("allow_hosts") or []]
    old = _get(_name(sid))
    if old:
        # Повтор того же запроса (бэкенд переспросил) — тот же контейнер. Чужой контейнер с тем же номером
        # (ручная проверка, прошлый запуск после сброса БД) — удалить: иначе сотрудник получит старую страницу
        # и чужой белый список, а сторож погасит контейнер по его старому сроку (18.12.2026, сессия 1).
        fresh = time.time() - int(old.labels.get("opsb.started", "0")) < SESSION_MAX_MIN * 60
        if fresh and old.labels.get("opsb.url") == url:
            return {"ok": True, "existed": True}
        w = _get(_wname(sid))
        if w:
            w.remove(force=True)
        old.remove(force=True, v=True)
    if len(_live()) >= MAX_SESSIONS:
        raise HTTPException(status_code=429, detail="нет свободного браузера")
    d = _session_dir(sid)
    (d / "downloads").mkdir(parents=True, exist_ok=True)
    (d / "steps").mkdir(parents=True, exist_ok=True)
    _own(d, d / "downloads", d / "steps")
    # Белый список адресов: всё запрещено, кроме хоста 1С и платформ из манифеста. Пароли браузер не сохраняет.
    policy = {"URLBlocklist": ["*"], "URLAllowlist": hosts + ["about:blank", "chrome://*"],
              "PasswordManagerEnabled": False, "AutofillAddressEnabled": False, "AutofillCreditCardEnabled": False,
              "DownloadDirectory": "/downloads", "PromptForDownloadLocation": False, "BrowserSignin": 0,
              "SyncDisabled": True, "ApplicationLocaleValue": "ru", "TranslateEnabled": False}
    if PROXY and PROXY_HOSTS:
        pac = ("function FindProxyForURL(url, host) { host = host.toLowerCase(); "
               f"if ({json.dumps(PROXY_HOSTS)}.indexOf(host) >= 0) return {json.dumps(PROXY)}; return 'DIRECT'; }}")
        policy["ProxySettings"] = {"ProxyMode": "pac_script",
                                   "ProxyPacUrl": "data:application/x-ns-proxy-autoconfig;base64,"
                                                  + base64.b64encode(pac.encode()).decode()}
    (d / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    host_d = f"{HOST_DATA_DIR}/s{sid}"
    labels = {"opsb.role": "browser", "opsb.id": str(sid), "opsb.started": str(int(time.time())), "opsb.url": url,
              "opsb.salt": secrets.token_hex(16)}
    ctl, view = _passwords(labels)
    dk.containers.run(
        IMAGE, name=_name(sid), detach=True, network=NETWORK, shm_size="1g", mem_limit=MEM_LIMIT,
        nano_cpus=1_000_000_000, labels=labels,
        environment={
            "PUID": "1000", "PGID": "1000", "TZ": "Asia/Almaty", "SUBFOLDER": f"/browser/s/{sid}/",
            "TITLE": "allkey · 1С", "NO_DECOR": "true",
            # Язык — русский: 1С по Accept-Language выбирает интерфейс (иначе en_US), скиллы описаны по русскому меню
            "LANG": "ru_RU.UTF-8", "LC_ALL": "ru_RU.UTF-8",
            "CHROME_CLI": f"--remote-debugging-port=9222 --no-first-run --disable-features=Translate --lang=ru "
                          f"--accept-lang=ru-RU,ru {url}",
            # Selkies: вход только через прокси browserd; роль viewer режет ввод на стороне сервера трансляции
            "SELKIES_ENABLE_BASIC_AUTH": "true", "SELKIES_BASIC_AUTH_USER": AUTH_USER,
            "SELKIES_BASIC_AUTH_PASSWORD": ctl, "SELKIES_BASIC_AUTH_VIEWONLY_PASSWORD": view,
            "SELKIES_ENABLE_CLIPBOARD": "in",          # вставить в 1С можно, вынести из сессии — нет
            "SELKIES_FILE_TRANSFERS": "none", "SELKIES_COMMAND_ENABLED": "false",
            "SELKIES_UI_SHOW_SIDEBAR": "false", "SELKIES_AUDIO_ON_START": "false",
        },
        tmpfs={"/config": "size=512m"},           # профиль и куки — только в памяти контейнера
        volumes={f"{host_d}/policy.json": {"bind": "/etc/chromium/policies/managed/allkey.json", "mode": "ro"},
                 f"{host_d}/downloads": {"bind": "/downloads", "mode": "rw"}},
    )
    return {"ok": True}


@app.get("/sessions/{sid}")
async def status(sid: int, request: Request):
    _check(request)
    c = _get(_name(sid))
    if c is None:
        return {"exists": False, "ready": False}
    ready = False
    try:
        async with httpx.AsyncClient(timeout=3) as h:
            r = await h.get(f"http://{_name(sid)}:3000/browser/s/{sid}/",
                            headers={"Authorization": _auth_header(c, "watch")})
            ready = r.status_code < 400
    except Exception:
        ready = False
    return {"exists": True, "state": c.status, "ready": ready and c.status == "running",
            "worker": bool(_get(_wname(sid)))}


@app.post("/sessions/{sid}/worker")
async def start_worker(sid: int, request: Request):
    _check(request)
    b = await request.json()
    if _get(_name(sid)) is None:
        raise HTTPException(status_code=404, detail="браузера нет")
    if _get(_wname(sid)):
        return {"ok": True, "existed": True}
    env = {"TASK_ID": str(int(b["task_id"])), "WORKER_TOKEN": str(b["worker_token"]), "OPS_API": BACKEND_API,
           "SESSION_DIR": "/session", "OPS_REPO": "/arty-ops",
           "WORKER_MODEL": os.environ.get("WORKER_MODEL", "claude-sonnet-5-5"),
           "WORKER_EFFORT": os.environ.get("WORKER_EFFORT", "medium"),
           "WORKER_MAX_USD": os.environ.get("WORKER_MAX_USD", "8")}
    volumes = {
        f"{HOST_DATA_DIR}/s{sid}": {"bind": "/session", "mode": "rw"},
        OPS_REPO_HOST: {"bind": "/arty-ops", "mode": "rw"},       # журнал прогона, коммит и push — как у слушателя
        GIT_KEY_DIR: {"bind": "/run/gitkey", "mode": "ro"},
        WORKER_ENV_FILE: {"bind": "/run/worker.env", "mode": "ro"},
    }
    if Path(GDRIVE_SA_SEEN).exists():                             # Диск подключён владельцем — только чтение
        volumes[GDRIVE_SA_FILE] = {"bind": "/run/gdrive-sa.json", "mode": "ro"}
    dk.containers.run(
        WORKER_IMAGE, name=_wname(sid), detach=True, network_mode=f"container:{_name(sid)}",
        mem_limit=WORKER_MEM_LIMIT, labels={"opsb.role": "worker", "opsb.id": str(sid)}, environment=env,
        volumes=volumes,
    )
    return {"ok": True}


@app.delete("/sessions/{sid}/worker")
async def stop_worker(sid: int, request: Request):
    _check(request)
    w = _get(_wname(sid))
    if w:
        w.remove(force=True)
    return {"ok": True}


@app.delete("/sessions/{sid}")
async def destroy(sid: int, request: Request):
    _check(request)
    for n in (_wname(sid), _name(sid)):
        c = _get(n)
        if c:
            c.remove(force=True, v=True)
    d = _session_dir(sid)
    for x in ("policy.json",):
        (d / x).unlink(missing_ok=True)
    shutil.rmtree(d / "downloads", ignore_errors=True)     # загрузки забирает агент по ходу; журнал steps — 30 дней
    return {"ok": True}


@app.get("/stats")
async def stats(request: Request):
    """Замер ресурсов: память контейнеров браузеров и воркеров."""
    _check(request)
    out = []
    for c in dk.containers.list(filters={"label": "opsb.role"}):
        s = c.stats(stream=False)
        out.append({"name": c.name, "mem_mb": round(s["memory_stats"].get("usage", 0) / 2**20),
                    "limit_mb": round(s["memory_stats"].get("limit", 0) / 2**20)})
    return {"items": out}


# --- экран для iframe ----------------------------------------------------------------------------------------

def _viewer(sid: int, request_cookies: dict, query_t: str | None):
    """(user_id, mode, set_cookie) или HTTPException. Ссылка — одноразовая, дальше cookie сессии.
    Клиент Selkies повторно запрашивает свой адрес (HEAD с тем же ?t=) — тогда действует уже выданная cookie."""
    if query_t:
        try:
            return _by_link(sid, query_t)
        except HTTPException:
            if not request_cookies.get(f"opsb_s{sid}"):
                raise
    return _by_cookie(sid, request_cookies)


def _by_link(sid: int, query_t: str):
    parts = query_t.split(".")
    if len(parts) != 6:
        raise HTTPException(status_code=404)
    s, uid, mode, exp, nonce, sig = parts
    body = ".".join(parts[:5])
    if not (s.isdigit() and exp.isdigit()) or int(s) != sid or int(exp) < time.time() or not hmac.compare_digest(sig, _sign("view:" + body)):
        raise HTTPException(status_code=404)
    if nonce in _used_nonces:
        raise HTTPException(status_code=404)
    _used_nonces[nonce] = time.time()
    cexp = int(time.time()) + COOKIE_TTL
    cbody = f"{sid}.{uid}.{mode}.{cexp}"
    return uid, mode, cbody + "." + _sign("cookie:" + cbody)


def _by_cookie(sid: int, request_cookies: dict):
    raw = request_cookies.get(f"opsb_s{sid}") or ""
    parts = raw.split(".")
    if len(parts) != 5:
        raise HTTPException(status_code=404)
    s, uid, mode, cexp, sig = parts
    if not (s.isdigit() and cexp.isdigit()) or int(s) != sid or int(cexp) < time.time() or not hmac.compare_digest(sig, _sign("cookie:" + ".".join(parts[:4]))):
        raise HTTPException(status_code=404)
    return uid, mode, None


@app.api_route("/browser/s/{sid}/{path:path}", methods=["GET", "POST", "HEAD"])
async def view_http(sid: int, path: str, request: Request):
    _uid, mode, cookie = _viewer(sid, request.cookies, request.query_params.get("t"))
    c = _get(_name(sid))
    if c is None:
        raise HTTPException(status_code=404)
    url = f"http://{_name(sid)}:3000/browser/s/{sid}/{path}"
    q = "&".join(f"{k}={v}" for k, v in request.query_params.items() if k != "t")
    fwd = {k: v for k, v in request.headers.items() if k.lower() in ("accept", "content-type", "range")}
    fwd["Authorization"] = _auth_header(c, mode)
    async with httpx.AsyncClient(timeout=30) as h:
        r = await h.request(request.method, url + (("?" + q) if q else ""), content=await request.body(), headers=fwd)
    headers = {k: v for k, v in r.headers.items()
               if k.lower() in ("content-type", "cache-control", "etag", "last-modified", "content-range")}
    resp = Response(content=r.content, status_code=r.status_code, headers=headers)
    if cookie:
        resp.set_cookie(f"opsb_s{sid}", cookie, max_age=COOKIE_TTL, httponly=True, secure=True, samesite="lax",
                        path=f"/browser/s/{sid}/")
    return resp


@app.websocket("/browser/s/{sid}/{path:path}")
async def view_ws(ws: WebSocket, sid: int, path: str):
    try:
        _uid, mode, _ = _viewer(sid, ws.cookies, None)
    except HTTPException:
        await ws.close(code=4404)
        return
    c = _get(_name(sid))
    if c is None:
        await ws.close(code=4404)
        return
    await ws.accept(subprotocol=(ws.scope.get("subprotocols") or [None])[0])
    q = "&".join(f"{k}={v}" for k, v in ws.query_params.items() if k != "t")
    up_url = f"ws://{_name(sid)}:3000/browser/s/{sid}/{path}" + (("?" + q) if q else "")
    # роль задаёт пароль: watch → viewer (Selkies сам не принимает ввод), input → управление
    async with websockets.connect(up_url, subprotocols=ws.scope.get("subprotocols") or None, max_size=None,
                                  extra_headers={"Authorization": _auth_header(c, mode)}) as up:

        async def client_to_up():
            while True:
                m = await ws.receive()
                if m["type"] == "websocket.disconnect":
                    break
                data = m.get("bytes")
                if data is not None:
                    await up.send(data)
                elif m.get("text") is not None:
                    await up.send(m["text"])

        async def up_to_client():
            async for msg in up:
                if isinstance(msg, bytes):
                    await ws.send_bytes(msg)
                else:
                    await ws.send_text(msg)

        tasks = [asyncio.create_task(client_to_up()), asyncio.create_task(up_to_client())]
        _done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()


# --- сторож ----------------------------------------------------------------------------------------------------

async def _reaper():
    while True:
        try:
            now = time.time()
            for c in dk.containers.list(all=True, filters={"label": "opsb.role=browser"}):
                started = int(c.labels.get("opsb.started", "0"))
                if now - started > (SESSION_MAX_MIN + 5) * 60:
                    sid = int(c.labels.get("opsb.id", "0"))
                    w = _get(_wname(sid))
                    if w:
                        w.remove(force=True)
                    c.remove(force=True, v=True)
            for d in DATA_DIR.glob("s*"):
                if d.is_dir() and now - d.stat().st_mtime > RETENTION_DAYS * 86400:
                    shutil.rmtree(d, ignore_errors=True)
            for n, ts in list(_used_nonces.items()):
                if now - ts > 600:
                    _used_nonces.pop(n, None)
        except Exception:
            pass
        await asyncio.sleep(60)


@app.on_event("startup")
async def _start():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    asyncio.create_task(_reaper())

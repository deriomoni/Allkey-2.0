"""ops_task — связь агента (Claude Code на сервере) с заданием на сайте allkey. Только этот один task_id.

Токен воркера (HMAC одного задания) и адрес API — из окружения контейнера; агент их не видит и не печатает.
Тела запросов — JSON в UTF-8 из Python (кириллица не портится).

    python3 /app/ops_task.py get                     — задание: статус, режим, inputs, control, approved_at (без секретов)
    python3 /app/ops_task.py progress "<строка>"     — строка о текущем шаге на баннере сайта
    python3 /app/ops_task.py checkpoint              — ждать, пока человек на паузе / управляет сам; 0 — можно дальше
    python3 /app/ops_task.py wait-approval "<что>"   — [стоп]: просить «Подтвердить» и ждать (до 50 мин)
    python3 /app/ops_task.py login-lost              — на экране форма входа 1С: задание назад в «ждёт входа», агент выходит
    python3 /app/ops_task.py can-irreversible <post|delete|close_period>
                                                     — 0 только если манифест разрешает И человек нажал «Подтвердить» И режим не plan

Коды выхода: 0 — ок; 2 — задание закрыто снаружи (отменено/истекло) — немедленно закончить работу; 3 — запрещено; 1 — ошибка.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = os.environ.get("OPS_API", "http://backend:8000/api/ops").rstrip("/")
TASK_ID = int(os.environ["TASK_ID"])
TOKEN = os.environ["WORKER_TOKEN"]
CLOSED = ("done", "failed", "cancelled", "expired")
STOP_FLAG = Path(os.environ.get("SESSION_DIR", "/session")) / "stop.json"


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(f"{API}/worker/tasks/{TASK_ID}{path}", data=data, method=method,
                                 headers={"X-Ops-Worker-Token": TOKEN,
                                          "Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except ValueError:
            return e.code, {}
    except (urllib.error.URLError, TimeoutError, OSError) as e:      # сайт недоступен — не падать с трассой
        return 0, {"error": type(e).__name__}


def task() -> dict:
    code, t = call("GET", "")
    if code != 200:
        raise SystemExit(f"задание недоступно: http {code}")
    return t


def status(s: str, note: str | None = None) -> int:
    code, _ = call("POST", "/status", {"status": s, "note": (note or "")[:500] or None})
    return code


def manifest_irreversible(skill: str) -> list:
    import yaml
    p = Path(os.environ.get("OPS_REPO", "/arty-ops")) / "skills" / skill / "manifest.yaml"
    try:
        return list((yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("irreversible") or [])
    except FileNotFoundError:
        return []


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "get":
        t = task()
        keep = ("id", "slug", "name", "bin", "skill_slug", "mode", "inputs", "text", "status", "control",
                "approved_at", "onec_url", "requested_at")
        print(json.dumps({k: t.get(k) for k in keep}, ensure_ascii=False, indent=1))
        return 2 if t.get("status") in CLOSED else 0
    if cmd == "progress":
        code = status("running", " ".join(args))
        return 2 if code == 409 else 0
    if cmd == "checkpoint":
        while True:
            t = task()
            if t.get("status") in CLOSED:
                print("задание закрыто: " + str(t.get("status")))
                return 2
            if t.get("control") in (None, "agent"):
                return 0
            time.sleep(5)
    if cmd == "wait-approval":
        if status("waiting_approval", " ".join(args) or "план готов — нажмите «Подтвердить»") == 409:
            return 2
        deadline = time.time() + 50 * 60
        while time.time() < deadline:
            time.sleep(10)
            t = task()
            if t.get("status") in CLOSED:
                print("задание закрыто: " + str(t.get("status")))
                return 2
            if t.get("approved_at"):
                status("running", "подтверждено человеком")
                print("подтверждено")
                return 0
        print("подтверждения нет 50 минут — закончить прогон итогом «план не утверждён»")
        return 3
    if cmd == "login-lost":
        status("awaiting_login", "сессия 1С закончилась или вход не выполнен — войдите снова и нажмите «Готово»")
        STOP_FLAG.write_text(json.dumps({"why": "login_lost"}), encoding="utf-8")
        print("задание возвращено в «ждёт входа»; закончи работу сейчас, без итога")
        return 0
    if cmd == "can-irreversible":
        kind = args[0] if args else ""
        t = task()
        if t.get("status") in CLOSED:
            return 2
        if t.get("mode") == "plan":
            print("запрещено: режим plan")
            return 3
        if kind not in manifest_irreversible(t.get("skill_slug") or ""):
            print("запрещено манифестом скилла (нет в irreversible) — только черновики")
            return 3
        if not t.get("approved_at"):
            print("нужно подтверждение человека: python3 /app/ops_task.py wait-approval \"<что именно>\"")
            return 3
        print("разрешено")
        return 0
    print("неизвестная команда: " + cmd)
    return 1


if __name__ == "__main__":
    sys.exit(main())

"""drive — Google Диск для агента на сервере. ТОЛЬКО ЧТЕНИЕ (knowledge/data-security.md: папки компаний —
только чтение; агент ничего не создаёт, не переименовывает, не перемещает и не удаляет).

Доступ — служебная учётная запись Google (ключ /run/gdrive-sa.json, кладёт владелец; агент файл не читает),
область drive.readonly. Видит только папки, которые владелец ей открыл («Объекты»).

    python3 /app/drive.py ls <folder_id>                 — содержимое папки (id, имя, тип, дата изменения, размер)
    python3 /app/drive.py find <folder_id> "<текст>"     — поиск по имени внутри папки и её подпапок (до 3 уровней)
    python3 /app/drive.py get <file_id> [<куда>]         — скачать файл (Google-таблицы — как xlsx, документы — pdf)
                                                           по умолчанию в /session/downloads/; печатает путь
"""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

KEY = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "/run/gdrive-sa.json")
OUT = Path(os.environ.get("SESSION_DIR", "/session")) / "downloads"
EXPORT = {"application/vnd.google-apps.spreadsheet":
          ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
          "application/vnd.google-apps.document": ("application/pdf", ".pdf")}
FOLDER = "application/vnd.google-apps.folder"


def svc():
    if not Path(KEY).exists():
        raise SystemExit("Диск не подключён: нет ключа служебной учётной записи на сервере (сообщить в итоге)")
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    cred = service_account.Credentials.from_service_account_file(
        KEY, scopes=["https://www.googleapis.com/auth/drive.readonly"])
    return build("drive", "v3", credentials=cred, cache_discovery=False)


def _list(s, folder: str, q_extra: str = "") -> list:
    out, token = [], None
    q = f"'{folder}' in parents and trashed = false" + q_extra
    while True:
        r = s.files().list(q=q, pageSize=200, pageToken=token, supportsAllDrives=True, includeItemsFromAllDrives=True,
                           fields="nextPageToken, files(id, name, mimeType, modifiedTime, size)").execute()
        out += r.get("files", [])
        token = r.get("nextPageToken")
        if not token:
            return out


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    cmd, a = sys.argv[1], sys.argv[2:]
    s = svc()
    if cmd == "ls":
        for f in sorted(_list(s, a[0]), key=lambda f: (f["mimeType"] != FOLDER, f["name"])):
            print(json.dumps(f, ensure_ascii=False))
        return 0
    if cmd == "find":
        text = (a[1] if len(a) > 1 else "").lower()
        level = [(a[0], "")]
        for _ in range(4):
            nxt = []
            for fid, path in level:
                for f in _list(s, fid):
                    p = f"{path}/{f['name']}"
                    if text in f["name"].lower():
                        print(json.dumps(f | {"path": p}, ensure_ascii=False))
                    if f["mimeType"] == FOLDER:
                        nxt.append((f["id"], p))
            level = nxt
        return 0
    if cmd == "get":
        from googleapiclient.http import MediaIoBaseDownload
        meta = s.files().get(fileId=a[0], fields="id, name, mimeType", supportsAllDrives=True).execute()
        dest = Path(a[1]) if len(a) > 1 else OUT
        dest.mkdir(parents=True, exist_ok=True)
        name = Path(meta["name"]).name
        if meta["mimeType"] in EXPORT:
            mime, ext = EXPORT[meta["mimeType"]]
            req, name = s.files().export_media(fileId=a[0], mimeType=mime), name + ext
        else:
            req = s.files().get_media(fileId=a[0], supportsAllDrives=True)
        buf = io.BytesIO()
        dl = MediaIoBaseDownload(buf, req)
        done = False
        while not done:
            _st, done = dl.next_chunk()
        p = dest / name
        p.write_bytes(buf.getvalue())
        print(str(p))
        return 0
    print("неизвестная команда: " + cmd)
    return 1


if __name__ == "__main__":
    sys.exit(main())

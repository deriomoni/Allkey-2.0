"""CLI модуля «Операции».

    python -m app.operations.cli schema-init          # таблицы + колонки + сиды всего приложения (entrypoint контейнера)
    python -m app.operations.cli sync                 # валидатор + синхронизация карточек
    python -m app.operations.cli sync --skip-validator
    python -m app.operations.cli grant-admin --user-id 1
    python -m app.operations.cli revoke-admin --user-id 1
    python -m app.operations.cli kgd-fetch --out PATH   # API КГД по всем живым карточкам → JSON вне репозитория
    python -m app.operations.cli grant-staff --email user@example.com   # роль «сотрудник» (экран «Компании»)
    python -m app.operations.cli revoke-staff --email user@example.com
    python -m app.operations.cli assign --email user@example.com --slug S     # компания на экране «Задания» сотрудника
    python -m app.operations.cli unassign --email user@example.com --slug S
    python -m app.operations.cli reports-load --file rows.json  # строки форм в ops_company_reports, только добавление
    python -m app.operations.cli reports-load --file plan.json --replace-source plan  # план поверх старого плана
    python -m app.operations.cli cabinet-queue list [--json]          # очередь на вход в кабинет (knp-watch)
    python -m app.operations.cli cabinet-queue add --slug S [--note T]
    python -m app.operations.cli cabinet-queue done --slug S [--result T]   # после прогона knp-watch
    python -m app.operations.cli cabinet-queue schedule [--every-days 14] [--apply]   # давно не проверяли → в очередь
    python -m app.operations.cli admins               # кому выдана роль admin модуля
    python -m app.operations.cli tasks add --slug S --skill K [--period P] [--mode M] [--text T]   # задание B-lite
    python -m app.operations.cli tasks list [--json]  # незавершённые задания

`sync` синхронизирует и карточки (clients/*/client.yaml), и скиллы (skills/*/manifest.yaml → ops_skills).

Выводит только счётчики и ошибки валидатора — без названий компаний; исключение — cabinet-queue
и tasks list (агенту нужен список компаний очереди).
"""
import argparse
import sys

from app.database import Base, SessionLocal, engine
import app.users.models  # noqa: F401
from app.operations import models  # noqa: F401
from app.operations.access import grant_admin, grant_staff, list_admins, list_staff, revoke_admin, revoke_staff, user_by_email
from app.operations.config import get_ops_settings
from app.operations.sync import sync_companies
from app.operations.skills import sync_skills
from app.operations.schema_sync import ensure_ops_schema


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="app.operations.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("schema-init")
    s = sub.add_parser("sync")
    s.add_argument("--skip-validator", action="store_true")
    g = sub.add_parser("grant-admin")
    g.add_argument("--user-id", type=int, required=True)
    rv = sub.add_parser("revoke-admin")
    rv.add_argument("--user-id", type=int, required=True)
    sub.add_parser("admins")
    rl = sub.add_parser("reports-load")
    rl.add_argument("--file", required=True, help="JSON [{slug, form, period, status, raw_value, source}]")
    rl.add_argument("--replace-source", default="", help="заменить строки этого источника (plan) набором из файла; "
                                                         "остальные источники не трогаются")
    cqp = sub.add_parser("cabinet-queue")
    cqp.add_argument("action", choices=["list", "add", "done", "schedule"])
    cqp.add_argument("--slug", default="")
    cqp.add_argument("--note", default="")
    cqp.add_argument("--result", default="")
    cqp.add_argument("--by", default="cli")
    cqp.add_argument("--json", action="store_true")
    cqp.add_argument("--every-days", type=int, default=14)
    cqp.add_argument("--apply", action="store_true", help="schedule: поставить в очередь (без флага — только показать)")
    tp = sub.add_parser("tasks")
    tp.add_argument("action", choices=["add", "list"])
    tp.add_argument("--slug", default="")
    tp.add_argument("--skill", default="")
    tp.add_argument("--period", default="")
    tp.add_argument("--input", action="append", default=[], help="name=value, можно несколько")
    tp.add_argument("--mode", default="")
    tp.add_argument("--text", default="")
    tp.add_argument("--by", default="cli")
    tp.add_argument("--json", action="store_true")
    gs = sub.add_parser("grant-staff")
    gs.add_argument("--email", required=True)
    rs = sub.add_parser("revoke-staff")
    rs.add_argument("--email", required=True)
    for name in ("assign", "unassign"):
        asg = sub.add_parser(name)
        asg.add_argument("--email", required=True)
        asg.add_argument("--slug", required=True)
    kf = sub.add_parser("kgd-fetch")
    kf.add_argument("--out", required=True, help="файл JSON (вне репозиториев)")
    kf.add_argument("--bins", default="", help="только эти БИН через запятую")
    kf.add_argument("--delay", type=float, default=0.4)
    kf.add_argument("--from-file", default="", help="не ходить в КГД: пересчитать normalized по сохранённому файлу")
    args = ap.parse_args(argv)
    if args.cmd == "schema-init":
        from app.db_init import init_db
        ddl = init_db(engine)
        print(f"schema-init: OK (новых колонок {len(ddl)})")
        return 0

    Base.metadata.create_all(bind=engine)
    ensure_ops_schema(engine)
    db = SessionLocal()
    try:
        if args.cmd == "sync":
            r = sync_companies(db, skip_validator=args.skip_validator)
            rc = 0
            if not r.ok:
                print("Синхронизация не выполнена.")
                if r.error:
                    print(r.error)
                for e in r.validator_errors:
                    print(e)
                rc = 1
            else:
                print(f"OK: всего {r.total} (активных {r.active}, архивных {r.inactive}); "
                      f"новых {r.created}, изменено {r.updated}, без изменений {r.unchanged}, "
                      f"пропало из репозитория {r.missing_in_repo}")
            sr = sync_skills(db)   # скиллы — независимо от карточек (B-lite)
            if sr.ok:
                print(f"Скиллы: всего {sr.total}; новых {sr.created}, изменено {sr.updated}, "
                      f"без изменений {sr.unchanged}, пропало {sr.missing_in_repo}, нечитаемых {sr.invalid}")
            else:
                print(f"Скиллы не синхронизированы: {sr.error}")
                rc = 1
            return rc
        if args.cmd == "kgd-fetch":
            from app.operations.kgd_batch import fetch_all, renormalize
            if args.from_file:
                return renormalize(args.from_file, args.out)
            return fetch_all(args.out, [b for b in args.bins.split(",") if b.strip()], args.delay)
        if args.cmd in ("grant-staff", "revoke-staff"):
            u = user_by_email(db, args.email)
            if u is None:
                print("Пользователь с таким email не найден.")
                return 1
            if args.cmd == "grant-staff":
                grant_staff(db, u.id, granted_by="cli")
                print(f"Роль «сотрудник» выдана: user_id={u.id}.")
                return 0
            ok = revoke_staff(db, u.id)
            print("Роль «сотрудник» снята." if ok else "У пользователя не было роли «сотрудник».")
            return 0 if ok else 1
        if args.cmd in ("assign", "unassign"):
            from app.operations import jobs as ops_jobs
            from app.operations.models import OpsCompany
            u = user_by_email(db, args.email)
            c = db.query(OpsCompany).filter(OpsCompany.slug == args.slug).first()
            if u is None or c is None:
                print("Пользователь или компания не найдены.")
                return 1
            if args.cmd == "assign":
                print("Доступ к компании выдан." if ops_jobs.assign(db, u, c) else "Доступ уже был.")
                return 0
            ok = ops_jobs.unassign(db, u, c)
            print("Доступ к компании снят." if ok else "Доступа к компании не было.")
            return 0 if ok else 1
        if args.cmd == "cabinet-queue":
            return _cabinet_queue(db, args)
        if args.cmd == "tasks":
            return _tasks(db, args)
        if args.cmd == "reports-load":
            import json
            from app.operations.reports_import import load_rows
            with open(args.file, encoding="utf-8") as f:
                data = json.load(f)
            if args.replace_source:
                from app.operations.reports_import import replace_source_rows
                r = replace_source_rows(db, data, args.replace_source)
                print(f"OK ({args.replace_source}): добавлено {r['created']}, обновлено {r['updated']}, без изменений "
                      f"{r['unchanged']}, убрано {r['removed']}; пропущено (занято историей) {r['skipped_other_source']}, "
                      f"компания не найдена {r['unknown_company']}, некорректных {r['invalid']}")
                return 0
            r = load_rows(db, data)
            print(f"OK: добавлено {r['created']}, уже были (не тронуты) {r['skipped_existing']}, "
                  f"компания не найдена {r['unknown_company']}, некорректных {r['invalid']}")
            return 0
        if args.cmd == "grant-admin":
            return 0 if grant_admin(db, args.user_id, granted_by="cli") else 1
        if args.cmd == "revoke-admin":
            ok = revoke_admin(db, args.user_id)
            print("Роль снята." if ok else "У пользователя не было роли admin модуля.")
            if ok and get_ops_settings().ops_admin_user_id == args.user_id:
                print("Внимание: это OPS_ADMIN_USER_ID — при следующем старте роль вернётся. Смените id в .env.")
            return 0 if ok else 1
        if args.cmd == "admins":
            for a in list_admins(db):
                env = " [OPS_ADMIN_USER_ID]" if a["is_env_admin"] else ""
                print(f"user_id={a['user_id']} {a['email']} granted_by={a['granted_by']} at={a['granted_at']}{env}")
            for a in list_staff(db):
                print(f"user_id={a['user_id']} {a['email']} role=staff granted_by={a['granted_by']} at={a['granted_at']}")
            return 0
    finally:
        db.close()
    return 2


def _cabinet_queue(db, args) -> int:
    import json
    from app.operations import cabinet_queue as cq
    from app.operations.models import OpsCompany
    if args.action == "list":
        items = [cq.entry_dict(e, c) for e, c in cq.open_entries(db)]
        if args.json:
            print(json.dumps(items, ensure_ascii=False, indent=1))
        else:
            for i in items:
                print(f"{i['slug']} | {i['name']} | {i['bin'] or '—'} | {i['reason_label']} | с {i['requested_at'][:10]}"
                      f" | последняя проверка {i['checked_at'] or 'не было'}{' | ' + i['note'] if i['note'] else ''}")
            print(f"В очереди: {len(items)}")
        return 0
    if args.action == "schedule":
        cands = cq.schedule_candidates(db, args.every_days)
        if not args.apply:
            print(f"Не проверялись {args.every_days}+ дней (или никогда) и не в очереди: {len(cands)}. Поставить — с --apply.")
            return 0
        for c in cands:
            cq.enqueue(db, c, "schedule", f"не проверялись {args.every_days}+ дней", by=args.by)
        print(f"Поставлено в очередь по расписанию: {len(cands)}")
        return 0
    c = db.query(OpsCompany).filter(OpsCompany.slug == args.slug).first() if args.slug else None
    if c is None:
        print("Компания не найдена (--slug).")
        return 1
    try:
        if args.action == "add":
            e, created = cq.enqueue(db, c, "manual", args.note, by=args.by)
            print(f"{'Поставлена' if created else 'Уже стоит'} в очередь: {c.slug} (запись {e.id}).")
            return 0
        e = cq.open_entry(db, c.id)
        if e is None:
            print(f"{c.slug}: в очереди нет — снимать нечего.")
            return 1
        cq.mark_done(db, e, by=args.by, result=args.result or "пройдена")
        print(f"Снята из очереди: {c.slug} (запись {e.id}).")
        return 0
    except cq.QueueError as err:
        print(f"Ошибка: {err}")
        return 1


def _tasks(db, args) -> int:
    import json
    from app.operations import tasks as ops_tasks
    from app.operations.models import OpsCompany, OpsSkill
    if args.action == "list":
        rows = ops_tasks.all_open(db)
        if args.json:
            print(json.dumps([ops_tasks.task_dict(t, c) for t, c in rows], ensure_ascii=False, indent=1))
            return 0
        for t, c in rows:
            print(f"#{t.id} | {c.slug} | {t.skill_slug} | {t.mode} | {t.status} | {t.inputs_json or {}} | {t.created_by}")
        if not rows:
            print("Незавершённых заданий нет.")
        return 0
    c = db.query(OpsCompany).filter(OpsCompany.slug == args.slug).first()
    if c is None:
        print("Компания не найдена.")
        return 1
    s = db.query(OpsSkill).filter(OpsSkill.slug == args.skill).first()
    inputs = {}
    if args.period:
        inputs["period"] = args.period
    for kv in args.input:
        k, _, v = kv.partition("=")
        inputs[k.strip()] = v
    try:
        t, warnings = ops_tasks.create_task(db, c, s, inputs, args.mode or None, args.text or None,
                                            by=args.by, staff=False)
    except ops_tasks.TaskError as e:
        print(f"Задание не создано: {e}")
        return 1
    print(f"Задание #{t.id} создано: {c.slug} {t.skill_slug} {t.mode} {t.inputs_json}")
    for w in warnings:
        print("Внимание: " + w)
    return 0


if __name__ == "__main__":
    sys.exit(main())

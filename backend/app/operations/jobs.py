"""Экран «Задания» для сотрудников (allkey-ops docs/tz-ops-browser-sessions.md, раздел «Интерфейс для сотрудников»).

Сотрудник видит только свои компании и запускает только открытые ему скиллы (enabled_for_staff — переключатель
администратора в «Служебном»), без свободного текста агенту, режим — не выше манифеста и никогда не execute
(проверяет tasks.create_task). Видит статусы и итоги только своих заданий. Администратор видит все компании и
все задания.

«Свои компании»:
- в карточке `responsible.email` совпадает с email сотрудника (без учёта регистра), или
- явный доступ: строка user_roles (role='staff', company_id=<компания>) — выдаёт владелец командой
  `cli assign --email … --slug …`. Такая строка ролей не даёт (effective_roles берёт только company_id IS NULL),
  это только назначение компании.
"""
from __future__ import annotations

from typing import List, Optional, Set

from sqlalchemy.orm import Session

from app.operations.models import OpsCompany, OpsTask, UserRoleAssignment
from app.users.models import User


def assigned_ids(db: Session, user: User) -> Set[int]:
    rows = (db.query(UserRoleAssignment.company_id)
            .filter(UserRoleAssignment.user_id == user.id, UserRoleAssignment.role == "staff",
                    UserRoleAssignment.company_id.isnot(None)).all())
    return {r[0] for r in rows}


def _resp_email(c: OpsCompany) -> str:
    return str((c.responsible_json or {}).get("email") or "").strip().lower()


def my_companies(db: Session, user: User, admin: bool) -> List[OpsCompany]:
    """Живые компании, по которым пользователь может ставить задания. Скрытые — только admin."""
    q = db.query(OpsCompany).filter(OpsCompany.active.is_(True), OpsCompany.missing_in_repo.is_(False))
    if not admin:
        q = q.filter(OpsCompany.hidden.is_(False))
    rows = q.order_by(OpsCompany.name).all()
    if admin:
        return rows
    me = (user.email or "").strip().lower()
    ids = assigned_ids(db, user)
    return [c for c in rows if c.id in ids or (me and _resp_email(c) == me)]


def can_launch(db: Session, user: User, admin: bool, company: Optional[OpsCompany]) -> bool:
    return company is not None and any(c.id == company.id for c in my_companies(db, user, admin))


def my_tasks(db: Session, user: User, admin: bool, limit: int = 200):
    q = db.query(OpsTask, OpsCompany).join(OpsCompany, OpsCompany.id == OpsTask.company_id)
    if not admin:
        q = q.filter(OpsTask.created_by == user.email, OpsCompany.hidden.is_(False))
    return q.order_by(OpsTask.requested_at.desc(), OpsTask.id.desc()).limit(limit).all()


def assign(db: Session, user: User, company: OpsCompany, by: str = "cli") -> bool:
    """Явный доступ сотрудника к компании. True — добавлен, False — уже был."""
    exists = (db.query(UserRoleAssignment)
              .filter(UserRoleAssignment.user_id == user.id, UserRoleAssignment.role == "staff",
                      UserRoleAssignment.company_id == company.id).first())
    if exists:
        return False
    db.add(UserRoleAssignment(user_id=user.id, role="staff", company_id=company.id, granted_by=by))
    db.commit()
    return True


def unassign(db: Session, user: User, company: OpsCompany) -> bool:
    n = (db.query(UserRoleAssignment)
         .filter(UserRoleAssignment.user_id == user.id, UserRoleAssignment.role == "staff",
                 UserRoleAssignment.company_id == company.id).delete())
    db.commit()
    return bool(n)

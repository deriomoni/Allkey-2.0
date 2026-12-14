"""Скиллы allkey-ops → ops_skills (B-lite, владелец 11.12.2026).

Синхронизация читает `skills/*/manifest.yaml` той же копии репозитория, что и карточки (ARTY_OPS_PATH);
`_template` и папки на «_» пропускаются. `enabled_for_staff` — переключатель администратора: синхронизация
его не меняет. В лог — только счётчики.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Tuple

import yaml
from sqlalchemy.orm import Session

from app.operations.config import get_ops_settings
from app.operations.models import OpsSkill

logger = logging.getLogger("app.operations")

MODES = ("check", "plan", "execute")
_MISSING = object()


@dataclass
class SkillSyncResult:
    ok: bool
    total: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    missing_in_repo: int = 0
    invalid: int = 0
    error: Optional[str] = None

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def skills_root() -> Path:
    raw = (get_ops_settings().arty_ops_path or "").strip()
    if not raw:
        raise ValueError("Не задан ARTY_OPS_PATH в .env")
    p = Path(raw) / "skills"
    if not p.is_dir():
        raise ValueError("В ARTY_OPS_PATH нет папки skills/")
    return p


def _list(v) -> Optional[List[str]]:
    if v is None:
        return None
    if isinstance(v, str):
        return [v]
    return [str(x) for x in v]


def manifest_to_columns(slug: str, m: dict) -> dict:
    mode = m.get("mode")
    applies = m.get("applies_when")
    return {
        "slug": slug,
        "title": (str(m["title"]) if m.get("title") else None),
        "version": (str(m["version"]) if m.get("version") is not None else None),
        "status": (str(m["status"]) if m.get("status") else None),
        "description": (str(m["description"]) if m.get("description") else None),
        "manifest_json": json.loads(json.dumps(m, ensure_ascii=False, default=str)),
        "needs": _list(m.get("needs")),
        "tools": _list(m.get("tools")),
        "applies_when": applies if isinstance(applies, dict) else {},
        "mode_default": mode if mode in MODES else None,
        "missing_in_repo": False,
    }


def skill_md_description(path: Path) -> Optional[str]:
    """description из frontmatter SKILL.md (блок между первыми строками `---`). Нет файла/шапки — None."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end < 0:
        return None
    try:
        fm = yaml.safe_load(text[3:end]) or {}
    except yaml.YAMLError:
        return None
    d = fm.get("description") if isinstance(fm, dict) else None
    return str(d).strip() if d else None


def load_manifests(root: Path) -> Tuple[List[Tuple[str, dict]], int]:
    out, invalid = [], 0
    for p in sorted(root.glob("*/manifest.yaml")):
        slug = p.parent.name
        if slug.startswith("_"):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                m = yaml.safe_load(f) or {}
        except yaml.YAMLError:
            invalid += 1
            continue
        if not isinstance(m, dict):
            invalid += 1
            continue
        # подсказка в окне «Запустить операцию» — description из шапки SKILL.md (B-lite.3), иначе из манифеста
        md = skill_md_description(p.parent / "SKILL.md")
        if md:
            m = {**m, "description": md}
        out.append((slug, m))
    return out, invalid


def sync_skills(db: Session) -> SkillSyncResult:
    try:
        root = skills_root()
    except ValueError as e:
        return SkillSyncResult(ok=False, error=str(e))
    manifests, invalid = load_manifests(root)
    now = dt.datetime.now(dt.timezone.utc)
    res = SkillSyncResult(ok=True, invalid=invalid)
    existing = {s.slug: s for s in db.query(OpsSkill).all()}
    seen = set()
    for slug, m in manifests:
        cols = manifest_to_columns(slug, m)
        seen.add(slug)
        obj = existing.get(slug)
        if obj is None:
            db.add(OpsSkill(**cols, enabled_for_staff=False, synced_at=now))
            res.created += 1
        else:
            if any(getattr(obj, k) != v for k, v in cols.items()):
                for k, v in cols.items():
                    setattr(obj, k, v)
                res.updated += 1
            else:
                res.unchanged += 1
            obj.synced_at = now
        res.total += 1
    for slug, obj in existing.items():
        if slug not in seen and not obj.missing_in_repo:
            obj.missing_in_repo = True
            res.missing_in_repo += 1
    db.commit()
    logger.info("ops: skills sync total=%d created=%d updated=%d unchanged=%d missing=%d invalid=%d",
                res.total, res.created, res.updated, res.unchanged, res.missing_in_repo, res.invalid)
    return res


# --- applies_when ------------------------------------------------------------------------------
# Ключ с точкой — путь от корня карточки (`tax.regime`, `tax.features.has_cash_register`).
# Ключ без точки ищется в корне, затем в tax.features, затем в tax (так в манифестах пишут
# `has_gph`, `has_import`, `is_forwarder` — признаки живут в client.yaml → tax.features).

def _path(card: dict, dotted: str):
    cur: Any = card
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def card_value(card: dict, key: str):
    if "." in key:
        return _path(card, key)
    for prefix in ("", "tax.features.", "tax."):
        v = _path(card, prefix + key)
        if v is not _MISSING:
            return v
    return _MISSING


def applies_failures(applies_when: Optional[dict], card: Optional[dict]) -> List[str]:
    """Условия applies_when, которые карточка не выполняет (пусто — скилл применим). Значения карточки не выводятся."""
    card = card or {}
    bad = []
    for key, want in (applies_when or {}).items():
        have = card_value(card, str(key))
        if have is _MISSING:
            bad.append(f"{key}: в карточке нет")
        elif isinstance(want, list):
            if have not in want:
                bad.append(f"{key}: нужно одно из {want}")
        elif have != want:
            bad.append(f"{key}: нужно {want}")
    return bad


def skill_dict(s: OpsSkill, full: bool = False) -> dict:
    m = s.manifest_json or {}
    d = {
        "slug": s.slug, "title": s.title, "version": s.version, "status": s.status,
        "description": s.description, "needs": s.needs or [], "tools": s.tools or [],
        "applies_when": s.applies_when or {}, "mode_default": s.mode_default,
        "inputs": m.get("inputs") or [], "depends_on": m.get("depends_on") or [],
        "enabled_for_staff": bool(s.enabled_for_staff), "missing_in_repo": bool(s.missing_in_repo),
        "synced_at": s.synced_at.isoformat() if s.synced_at else None,
    }
    if full:
        d["manifest_json"] = m
    return d

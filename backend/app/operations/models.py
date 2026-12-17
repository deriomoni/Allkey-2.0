"""Таблицы модуля «Операции»: этап A (ops_companies, ops_company_reports, user_roles), очередь кабинета, B-lite (ops_skills, ops_tasks).

Миграция аддитивная, как во всём проекте: новые таблицы создаёт
`Base.metadata.create_all` при старте (Alembic в проекте нет). Типы переносимые
(JSONB/ARRAY на Postgres, JSON на SQLite в тестах).
"""
from sqlalchemy import (
    JSON, Boolean, Column, Date, DateTime, Float, ForeignKey, Integer, String, Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.sql import func

from app.database import Base

JsonType = JSON().with_variant(JSONB(), "postgresql")
TextList = JSON().with_variant(ARRAY(Text()), "postgresql")


class OpsCompany(Base):
    """Карточка компании — проекция clients/<slug>/client.yaml из arty-ops."""

    __tablename__ = "ops_companies"

    id = Column(Integer, primary_key=True)
    slug = Column(String, unique=True, nullable=False, index=True)
    # name — отображаемое («Abyroi T ТОО»), legal_name — как в документах
    # («Товарищество с ограниченной ответственностью "Abyroi T"»).
    name = Column(String, nullable=False)
    legal_name = Column(String, nullable=True)
    bin = Column(String(12), nullable=True)
    aliases = Column(TextList, nullable=True)
    card_json = Column(JsonType, nullable=False)

    tax_regime = Column(String, nullable=True)
    vat_payer = Column(Boolean, nullable=True)

    drive_folder_name = Column(String, nullable=True)
    drive_root_folder_id = Column(String, nullable=True)
    drive_agent_folder_id = Column(String, nullable=True)

    onec_kind = Column(String, nullable=True)
    onec_url = Column(String, nullable=True)
    onec_login = Column(String, nullable=True)
    onec_note = Column(String, nullable=True)
    run_on = Column(String, nullable=True)
    closed_through = Column(Date, nullable=True)

    responsible_json = Column(JsonType, nullable=True)

    active = Column(Boolean, nullable=False, default=True)
    inactive_reason = Column(String, nullable=True)
    inactive_since = Column(Date, nullable=True)
    # Карточки из репозитория не удаляются; если папка пропала — только помечаем.
    missing_in_repo = Column(Boolean, nullable=False, default=False, server_default="false")
    # ТЗ 1.1 п. 9: скрытую компанию видит только admin; для остальных ролей её нет в API.
    hidden = Column(Boolean, nullable=False, default=False, server_default="false")

    synced_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class OpsCompanyReport(Base):
    """Статус формы по компании за период."""

    __tablename__ = "ops_company_reports"
    __table_args__ = (UniqueConstraint("company_id", "form", "period", name="uq_ops_report_company_form_period"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("ops_companies.id", ondelete="CASCADE"), nullable=False, index=True)
    form = Column(String, nullable=False)
    period = Column(String, nullable=False)
    # due | submitted | accepted | rejected | not_required
    status = Column(String, nullable=False)
    raw_value = Column(String, nullable=True)  # что было в ячейке исходного файла
    # import_xlsx | knp_watch | manual
    source = Column(String, nullable=False)
    evidence_drive_file_id = Column(String, nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class OpsObligationFlag(Base):
    """Подозрение на обязательство по сдаче формы — проекция client.yaml → obligation_flags.

    Источник правды — карточка; таблица пересобирается при синхронизации. idx — позиция
    флага в списке карточки (по нему UI адресует решение).
    """

    __tablename__ = "ops_obligation_flags"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("ops_companies.id", ondelete="CASCADE"), nullable=False, index=True)
    idx = Column(Integer, nullable=False)
    form = Column(String, nullable=False)
    status = Column(String, nullable=False)  # suspected | confirmed | dismissed
    period = Column(String, nullable=True)
    trigger_json = Column(JsonType, nullable=True)  # список оснований
    source = Column(String, nullable=True)
    raised_at = Column(String, nullable=True)
    decided_by = Column(String, nullable=True)
    decided_at = Column(String, nullable=True)
    reason = Column(Text, nullable=True)
    synced_at = Column(DateTime(timezone=True), server_default=func.now())


class UserRoleAssignment(Base):
    """Роли модуля «Операции». Это не users.role и не лицензии."""

    __tablename__ = "user_roles"
    __table_args__ = (UniqueConstraint("user_id", "role", "company_id", name="uq_user_roles_user_role_company"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    # admin | operator | keyholder | viewer | client
    role = Column(String, nullable=False)
    # admin — без company_id
    company_id = Column(Integer, ForeignKey("ops_companies.id", ondelete="CASCADE"), nullable=True)
    granted_by = Column(String, nullable=True)  # "env", "cli"
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class OpsCabinetQueue(Base):
    """Очередь компаний на вход в кабинет налогоплательщика (knp-watch, владелец 24.11.2026).

    Открытая запись — done_at IS NULL; по компании открыта не больше одной (проверяет код).
    knp-watch берёт открытые записи и после прогона по компании закрывает запись (done_at, result).
    Закрытые записи не удаляются — это история входов.
    """

    __tablename__ = "ops_cabinet_queue"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("ops_companies.id", ondelete="CASCADE"), nullable=False, index=True)
    # manual — поставил человек; schedule — расписание (давно не проверяли); deadline — перед сроком формы
    reason = Column(String, nullable=False)
    note = Column(Text, nullable=True)
    requested_by = Column(String, nullable=True)  # email или "cli"
    requested_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # «взята в работу» исполнителем (POST …/take): чтобы второй слушатель не взял ту же компанию
    taken_at = Column(DateTime(timezone=True), nullable=True)
    taken_by = Column(String, nullable=True)
    done_at = Column(DateTime(timezone=True), nullable=True)
    done_by = Column(String, nullable=True)
    result = Column(Text, nullable=True)  # «пройдена» / «частично» / «ошибка входа» / «снято вручную» …


class OpsSkill(Base):
    """Скилл allkey-ops — проекция skills/<slug>/manifest.yaml (B-lite, владелец 11.12.2026).

    Источник правды — манифест; таблица пересобирается синхронизацией (`cli sync`, POST /skills/sync).
    Исключение — `enabled_for_staff`: переключатель администратора, синхронизация его не трогает.
    """

    __tablename__ = "ops_skills"

    id = Column(Integer, primary_key=True)
    slug = Column(String, unique=True, nullable=False, index=True)
    title = Column(String, nullable=True)
    version = Column(String, nullable=True)
    status = Column(String, nullable=True)        # dev | beta | prod — из манифеста
    description = Column(Text, nullable=True)      # manifest.description, если есть
    manifest_json = Column(JsonType, nullable=False)
    needs = Column(TextList, nullable=True)
    tools = Column(TextList, nullable=True)
    applies_when = Column(JsonType, nullable=True)
    mode_default = Column(String, nullable=True)   # manifest.mode
    # Открыт ли скилл сотрудникам — решает владелец поимённо, не из манифеста и не по status.
    enabled_for_staff = Column(Boolean, nullable=False, default=False, server_default="false")
    # Папка скилла пропала из репозитория — запись не удаляется (история заданий), новые задания не создаются.
    missing_in_repo = Column(Boolean, nullable=False, default=False, server_default="false")
    synced_at = Column(DateTime(timezone=True), nullable=True)


class OpsTask(Base):
    """Задание на прогон скилла по компании (B-lite: очередь → слушатель на компьютере администратора → /ops-run).

    Одно задание = один прогон: поля прогона лежат здесь (ops_runs появится вместе с воркером).
    Незавершённое — status не в (done, failed, cancelled); по компании и скиллу не больше одного (проверяет код).
    Закрытые задания не удаляются — это история.
    """

    __tablename__ = "ops_tasks"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("ops_companies.id", ondelete="CASCADE"), nullable=False, index=True)
    created_by = Column(String, nullable=True)     # email или "cli"
    source = Column(String, nullable=False, default="manual", server_default="manual")
    skill_slug = Column(String, nullable=False, index=True)
    inputs_json = Column(JsonType, nullable=True)
    mode = Column(String, nullable=False)          # check | plan | execute
    text = Column(Text, nullable=True)             # до 2000 символов
    run_on = Column(String, nullable=False, default="manual", server_default="manual")
    # queued → taken → running → waiting_approval → done | failed | cancelled
    status = Column(String, nullable=False, default="queued", server_default="queued", index=True)
    taken_at = Column(DateTime(timezone=True), nullable=True)
    taken_by = Column(String, nullable=True)
    requested_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    status_note = Column(Text, nullable=True)      # note из POST …/status
    result_summary = Column(Text, nullable=True)
    journal_ref = Column(String, nullable=True)
    docs_created_json = Column(JsonType, nullable=True)
    tokens_in = Column(Integer, nullable=True)
    tokens_out = Column(Integer, nullable=True)
    cost_usd = Column(Float, nullable=True)
    plan_edits = Column(Integer, nullable=True)
    error = Column(Text, nullable=True)
    # Вход в 1С человеком (allkey-ops docs/tz-ops-browser-sessions.md, этап 1): задание скилла с needs: 1c
    # ждёт, пока человек сам войдёт в 1С и нажмёт «Готово». Логин и пароль сюда не попадают никогда.
    # awaiting_login → login_done → taken → running → done | failed; awaiting_login без «Готово» 15 мин → expired.
    login_flow = Column(Boolean, nullable=False, default=False, server_default="false")
    onec_base = Column(String, nullable=True, index=True)        # хост+путь базы: одна активная операция на базу
    login_deadline = Column(DateTime(timezone=True), nullable=True)
    # Вкладку 1С открывает слушатель в своей группе вкладок Chrome (вкладка, открытая сайтом, расширению
    # недоступна, а сессия веб-клиента 1С живёт во вкладке входа). Отметка — когда открыл.
    tab_opened_at = Column(DateTime(timezone=True), nullable=True)
    login_done_at = Column(DateTime(timezone=True), nullable=True)
    login_done_by = Column(String, nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)  # «Подтвердить» на [стоп] (waiting_approval)
    approved_by = Column(String, nullable=True)
    banner_dismissed_at = Column(DateTime(timezone=True), nullable=True)


class OpsBrowserSession(Base):
    """Сессия серверного браузера (этап 2): один контейнер Chromium на операцию, удаляется вместе с профилем.

    created → browser_starting → awaiting_login (человек видит экран, агент к браузеру не подключён) →
    login_done → running (агент подключён по CDP, человек смотрит; «Пауза» / «Забрать управление») →
    finished | failed | expired → destroyed. Логин и пароль сюда не попадают: их вводит человек в браузере.
    """

    __tablename__ = "ops_browser_sessions"

    id = Column(Integer, primary_key=True)
    task_id = Column(Integer, ForeignKey("ops_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    state = Column(String, nullable=False, default="created", server_default="created", index=True)
    control = Column(String, nullable=False, default="agent", server_default="agent")   # agent | paused | human
    container = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    last_activity_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    destroyed_at = Column(DateTime(timezone=True), nullable=True)
    error = Column(Text, nullable=True)


class OpsNotifySent(Base):
    """Отправленные письма об уведомлениях КГД — чтобы одно уведомление не уходило дважды."""

    __tablename__ = "ops_notify_sent"

    id = Column(Integer, primary_key=True)
    key = Column(String, nullable=False, unique=True, index=True)
    subject = Column(Text, nullable=True)
    sent_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

"""Модели базы данных NEXUS AI.

Все данные прототипа хранятся в SQLite (переход на PostgreSQL возможен
без изменения моделей — используются только переносимые типы SQLAlchemy).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Optional

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.permissions import Role
from app.database.base import Base


class Plan(str, Enum):
    """Тарифы подписки (существуют отдельно от ролей)."""

    FREE = "free"
    TRIAL = "trial"
    PREMIUM = "premium"
    PRO = "pro"
    OWNER = "owner"


class SubStatus(str, Enum):
    ACTIVE = "active"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class SubSource(str, Enum):
    PURCHASE = "purchase"   # оплата Telegram Stars
    MANUAL = "manual"       # ручная выдача администратором (не считается покупкой)
    PROMO = "promo"         # промокод


class PaymentStatus(str, Enum):
    PENDING = "pending"
    COMPLETED = "completed"
    PENDING_ACTIVATION = "pending_activation"  # оплата получена, активация не удалась
    REFUNDED = "refunded"
    FAILED = "failed"


class TxKind(str, Enum):
    ACCRUAL = "accrual"          # начисление (подписка, акция)
    SPEND = "spend"              # списание за запрос
    RESERVE = "reserve"          # резерв перед запросом
    REFUND = "refund"            # возврат резерва/ошибки
    MANUAL_GRANT = "manual_grant"
    MANUAL_REVOKE = "manual_revoke"


class TicketStatus(str, Enum):
    NEW = "new"
    ACCEPTED = "accepted"
    IN_PROGRESS = "in_progress"
    WAITING_USER = "waiting_user"
    TRANSFERRED = "transferred"
    RESOLVED = "resolved"
    REJECTED = "rejected"
    CLOSED = "closed"


class TicketCategory(str, Enum):
    PAYMENT = "payment"              # проблема с оплатой
    SUBSCRIPTION = "subscription"    # проблема с подпиской
    AI_ERROR = "ai_error"            # ошибка нейросети
    GENERATION_ERROR = "generation_error"
    APP_ERROR = "app_error"          # ошибка приложения
    PROPOSAL = "proposal"            # предложение
    BLOCK_APPEAL = "block_appeal"    # обжалование блокировки
    OTHER = "other"


class TicketAuthor(str, Enum):
    USER = "user"
    STAFF = "staff"
    SYSTEM = "system"
    NOTE = "note"  # внутренняя заметка


class ModelStatus(str, Enum):
    OK = "ok"
    BUSY = "busy"
    QUOTA = "quota"          # исчерпана квота
    DOWN = "down"            # недоступна
    UNCONFIGURED = "unconfigured"  # не настроена


class ProviderStatus(str, Enum):
    OK = "ok"
    ERROR = "error"
    UNCONFIGURED = "unconfigured"
    DISABLED = "disabled"


# ---------------------------------------------------------------------------
# Пользователи и подписки
# ---------------------------------------------------------------------------


class User(Base):
    __tablename__ = "users"

    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    first_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    last_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    language_code: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)

    role: Mapped[str] = mapped_column(String(16), default=Role.USER.value, nullable=False)
    plan: Mapped[str] = mapped_column(String(16), default=Plan.FREE.value, nullable=False)
    plan_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    trial_used: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Режим предпросмотра тарифа (только для владельца, не меняет настоящую роль)
    preview_plan: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)

    credits: Mapped[Decimal] = mapped_column(
        Numeric(20, 3), default=Decimal("0"), nullable=False
    )

    blocked_until: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    block_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    warnings: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Настройки уведомлений
    mute_broadcast: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notify_limits: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    active_dialog_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)

    # Агрегированная статистика профиля
    requests_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens_in_total: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    tokens_out_total: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    images_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    videos_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    audio_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )

    subscriptions: Mapped[list["Subscription"]] = relationship(
        back_populates="user", lazy="selectin"
    )
    tickets: Mapped[list["SupportTicket"]] = relationship(
        back_populates="user", lazy="noload"
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<User {self.telegram_id} {self.username or self.first_name}>"


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("payment_charge_id", name="uq_subscriptions_payment_charge_id"),
        Index("ix_subscriptions_user_status", "user_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False
    )
    plan: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(16), default=SubSource.MANUAL.value)
    amount_stars: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default=SubStatus.ACTIVE.value)
    payment_charge_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)

    # Флаги уведомлений (не дублируются при перезапуске)
    notified_24h: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notified_3h: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notified_expired: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    created_by: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )

    user: Mapped["User"] = relationship(back_populates="subscriptions")


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint(
            "telegram_payment_charge_id", name="uq_payments_telegram_payment_charge_id"
        ),
        Index("ix_payments_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False
    )
    telegram_payment_charge_id: Mapped[str] = mapped_column(String(128), nullable=False)
    invoice_payload: Mapped[str] = mapped_column(String(255), nullable=False)
    amount_stars: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="XTR", nullable=False)
    plan: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), default=PaymentStatus.PENDING.value, nullable=False
    )
    note: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )


# ---------------------------------------------------------------------------
# Пятичасовые лимиты и суточные счётчики
# ---------------------------------------------------------------------------


class LimitPeriod(Base):
    """Активный пятичасовой период лимитов пользователя.

    Период начинается с первого разрешённого запроса; неиспользованные
    лимиты не накапливаются; данные переживают перезапуск.
    """

    __tablename__ = "limit_periods"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.telegram_id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    period_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    messages_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    photo_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    docs_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    image_gen_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class DailyCounter(Base):
    """Суточные счётчики (сброс00:00 UTC)."""

    __tablename__ = "daily_counters"
    __table_args__ = (UniqueConstraint("user_id", "day", name="uq_daily_counters_user_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    video_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    music_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sounds_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    model3d_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class PlanLimit(Base):
    """Лимиты по тарифам (редактируются администратором).

    Значения: >0 — квота, 0 — доступ запрещён, -1 — без ограничений (∞).
    """

    __tablename__ = "plan_limits"

    plan: Mapped[str] = mapped_column(String(16), primary_key=True)
    messages: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    photo: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    docs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    image_gen: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    video: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    music: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sounds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    model3d: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )


# ---------------------------------------------------------------------------
# AI-кредиты (NEXUS Credits)
# ---------------------------------------------------------------------------


class CreditTransaction(Base):
    __tablename__ = "credit_transactions"
    __table_args__ = (
        Index("ix_credit_transactions_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False
    )
    delta: Mapped[Decimal] = mapped_column(Numeric(20, 3), nullable=False)
    balance_after: Mapped[Decimal] = mapped_column(Numeric(20, 3), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )


class MediaBillingJob(Base):
    """Долговечный резерв медиаоперации без хранения запроса или результата."""

    __tablename__ = "media_billing_jobs"
    __table_args__ = (Index("ix_media_billing_jobs_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    reserved_nc: Mapped[Decimal] = mapped_column(Numeric(20, 3), nullable=False)
    actual_nc: Mapped[Optional[Decimal]] = mapped_column(Numeric(20, 3), nullable=True)
    provider_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class WelcomeBonusGrant(Base):
    """Отметка об однократном приветственном начислении."""

    __tablename__ = "welcome_bonus_grants"
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


# ---------------------------------------------------------------------------
# Диалоги с ИИ
# ---------------------------------------------------------------------------


class Dialog(Base):
    __tablename__ = "dialogs"
    __table_args__ = (Index("ix_dialogs_user_updated", "user_id", "updated_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(120), default="Новый диалог", nullable=False)
    model_slug: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )


class GroupSettings(Base):
    """Настройки одной Telegram-группы; безопасные значения по умолчанию."""
    __tablename__ = "group_settings"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    response_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="mention")
    payer_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="sender")


class GroupAccountLink(Base):
    """Пользователь подтвердил /start в личном чате с этим ботом."""
    __tablename__ = "group_account_links"

    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class GroupModelSetting(Base):
    """Общая выбранная модель группы; отсутствие строки означает глобальную модель."""
    __tablename__ = "group_model_settings"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    model_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True)


class GroupPreferences(Base):
    """Личные параметры работы в группах; не меняют личные диалоги."""
    __tablename__ = "group_preferences"

    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), primary_key=True)
    model_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True)
    style: Mapped[str] = mapped_column(String(16), nullable=False, default="normal")
    length: Mapped[str] = mapped_column(String(16), nullable=False, default="standard")
    memory_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class GroupDuelMemory(Base):
    """Ограниченная память участника о диалогах моделей в одной группе."""
    __tablename__ = "group_duel_memory"
    __table_args__ = (Index("ix_group_duel_memory_owner", "chat_id", "user_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False)
    topic: Mapped[str] = mapped_column(String(500), nullable=False)
    speaker: Mapped[str] = mapped_column(String(120), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class GroupArchiveEntry(Base):
    """Новые обращения группы: доступны участникам только своей группы."""
    __tablename__ = "group_archive_entries"
    __table_args__ = (Index("ix_group_archive_chat_time", "chat_id", "created_at"),
                      Index("ix_group_archive_expiry", "expires_at"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class GroupDialog(Base):
    """Отдельный контекст каждого участника в каждой группе."""
    __tablename__ = "group_dialogs"
    __table_args__ = (UniqueConstraint("chat_id", "user_id", name="uq_group_dialog_chat_user"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False)
    dialog_id: Mapped[int] = mapped_column(Integer, ForeignKey("dialogs.id", ondelete="CASCADE"), nullable=False, unique=True)


class DialogMessage(Base):
    __tablename__ = "dialog_messages"
    __table_args__ = (Index("ix_dialog_messages_dialog_id", "dialog_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dialog_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dialogs.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)  # user/assistant/system
    content: Mapped[str] = mapped_column(Text, nullable=False)
    model_slug: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    credits_spent: Mapped[Decimal] = mapped_column(
        Numeric(20, 3), default=Decimal("0"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )


# ---------------------------------------------------------------------------
# Реестр провайдеров и моделей
# ---------------------------------------------------------------------------


class Provider(Base):
    __tablename__ = "providers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="openai_compatible", nullable=False)
    base_url: Mapped[str] = mapped_column(String(255), nullable=False)
    # Название переменной окружения с ключом (предпочтительный способ)
    api_key_env: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Или литеральный ключ в БД (только для ручного подключения; не отображается целиком)
    api_key: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), default=ProviderStatus.UNCONFIGURED.value, nullable=False
    )
    last_check_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )

    models: Mapped[list["AIModel"]] = relationship(
        back_populates="provider", lazy="selectin"
    )


class AIModel(Base):
    __tablename__ = "ai_models"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("providers.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    category: Mapped[str] = mapped_column(String(24), default="text", nullable=False)
    # csv-список возможностей: text, vision, code, math, translation...
    capabilities: Mapped[str] = mapped_column(String(255), default="text", nullable=False)
    is_free: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # csv-список доступных тарифов (пусто = всем); OWNER доступно всегда
    allowed_plans: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    context_length: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # 0 = не указано
    max_output: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Цены за 1М токенов в USD (0 = не настроено владельцем)
    price_in: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=0, nullable=False)
    price_out: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=0, nullable=False)
    price_reasoning: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 6), nullable=True)

    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), default=ModelStatus.UNCONFIGURED.value, nullable=False
    )
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    timeout_s: Mapped[int] = mapped_column(Integer, default=60, nullable=False)

    avg_latency_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    requests_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    errors_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    provider: Mapped["Provider"] = relationship(back_populates="models")


class RequestStat(Base):
    """Фактическая статистика запросов (для мониторинга и финансов)."""

    __tablename__ = "request_stats"
    __table_args__ = (
        Index("ix_request_stats_created", "created_at"),
        Index("ix_request_stats_user_created", "user_id", "created_at"),
        Index("ix_request_stats_model_created", "model_slug", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    model_slug: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    provider_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(24), default="chat", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="ok", nullable=False)
    latency_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(14, 6), default=0, nullable=False)
    credits: Mapped[Decimal] = mapped_column(Numeric(14, 3), default=0, nullable=False)
    # Тариф пользователя на момент запроса (для бюджета пробных подписок)
    plan_at: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    error_kind: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )


# ---------------------------------------------------------------------------
# Техническая поддержка
# ---------------------------------------------------------------------------


class SupportTicket(Base):
    __tablename__ = "support_tickets"
    __table_args__ = (
        UniqueConstraint("number", name="uq_support_tickets_number"),
        Index("ix_support_tickets_user_created", "user_id", "created_at"),
        Index("ix_support_tickets_status", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), default=TicketStatus.NEW.value, nullable=False
    )
    assignee_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    rating: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    reopen_until: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    user_last_msg_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    staff_last_reply_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    user: Mapped["User"] = relationship(back_populates="tickets")
    messages: Mapped[list["TicketMessage"]] = relationship(
        back_populates="ticket", lazy="selectin", order_by="TicketMessage.id"
    )


class TicketMessage(Base):
    __tablename__ = "ticket_messages"
    __table_args__ = (Index("ix_ticket_messages_ticket_id", "ticket_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("support_tickets.id", ondelete="CASCADE"), nullable=False
    )
    author_type: Mapped[str] = mapped_column(String(16), nullable=False)
    author_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    attachment_kind: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    attachment_file_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    attachment_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )

    ticket: Mapped["SupportTicket"] = relationship(back_populates="messages")


# ---------------------------------------------------------------------------
# Служебные таблицы
# ---------------------------------------------------------------------------


class ActionLog(Base):
    __tablename__ = "action_logs"
    __table_args__ = (Index("ix_action_logs_created", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    actor_role: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    target_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )


class Broadcast(Base):
    __tablename__ = "broadcasts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    admin_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    audience: Mapped[str] = mapped_column(String(32), default="all", nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    photo_file_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="draft", nullable=False)
    total_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sent_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class Setting(Base):
    """Глобальные настройки, редактируемые через админ-панель."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)  # JSON или строка
    updated_by: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )


class AlertLog(Base):
    """Журнал системных уведомлений (защита от дублей)."""

    __tablename__ = "alert_logs"
    __table_args__ = (Index("ix_alert_logs_key_sent", "key", "sent_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(120), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )


class PromoCode(Base):
    __tablename__ = "promo_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    plan: Mapped[str] = mapped_column(String(16), nullable=False)
    duration_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    credits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_uses: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    used_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )


class PromoRedemption(Base):
    """Учёт конкретного кода; история сохраняется при удалении промокода."""
    __tablename__ = "promo_redemptions"
    __table_args__ = (UniqueConstraint("user_id", "code", name="uq_promo_redemption_user_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    subscription_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class RequestQuota(Base):
    """Счётчик попыток запросов за пятичасовой период."""
    __tablename__ = "request_quotas"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class PendingBotMessageDeletion(Base):
    """Очередь удаления только сообщений, созданных самим ботом."""
    __tablename__ = "pending_bot_message_deletions"
    __table_args__ = (UniqueConstraint("chat_id", "message_id"), Index("ix_bot_deletion_due", "delete_after"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    delete_after: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class TrackedBotMessage(Base):
    """Только идентификаторы исходящих сообщений бота для ручного удаления."""
    __tablename__ = "tracked_bot_messages"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)

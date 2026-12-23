"""Конфигурация приложения NEXUS AI (pydantic-settings).

Все параметры читаются из переменных окружения или файла .env.
Критические параметры (токен, OWNER_ID) проверяются при запуске.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки бота. Имена полей соответствуют переменным окружения."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Общие ---
    app_name: str = "NEXUS AI"
    bot_token: str = ""
    owner_id: int = 0
    database_url: str = "sqlite+aiosqlite:///./data/nexus.db"
    notify_chat_id: Optional[int] = None  # куда слать уведомления (по умолчанию OWNER_ID)
    log_level: str = "INFO"

    # --- Платежи Telegram Stars (по умолчанию выключены) ---
    payments_enabled: bool = False
    trial_price_stars: int = 9
    premium_price_stars: int = 99
    pro_price_stars: int = 249
    trial_duration_hours: int = 168  # ровно 7 дней
    premium_duration_days: int = 30
    pro_duration_days: int = 30
    trial_credits: int = 5000
    premium_credits: int = 60000
    pro_credits: int = 160000

    # --- Лимиты и экономика ---
    limit_period_hours: int = 5  # длина периода лимитов (не менять без обсуждения)
    usd_per_credit: Decimal = Decimal("0.00001")  # 1000 NC = 0.01 USD
    rate_limit_per_minute: int = 30
    request_timeout_s: float = 60.0
    ai_max_history: int = 20  # сколько последних сообщений отдаём провайдеру
    ai_default_max_tokens: int = 2048

    # --- Бюджеты (USD) ---
    budget_daily_usd: Decimal = Decimal("5")
    budget_monthly_usd: Decimal = Decimal("100")
    budget_trial_pool_usd: Decimal = Decimal("20")
    stars_usd_rate: Decimal = Decimal("0.01")  # расчётный курс Stars->USD для аналитики

    # --- Ограничения файлов ---
    max_photo_mb: int = 10
    max_doc_mb: int = 20
    max_doc_chars: int = 40000

    # --- Локальное распознавание голосовых (по умолчанию выключено) ---
    stt_enabled: bool = False
    stt_whisper_cli: str = "whisper-cli"
    stt_whisper_model: str = ""
    stt_ffmpeg: str = "ffmpeg"

    # --- Поддержка ---
    support_stale_hours: int = 12
    support_max_open_per_day: int = 3

    # --- AI-провайдеры (ключи только из окружения) ---
    openai_api_key: Optional[str] = None
    openai_base_url: str = "https://api.openai.com/v1"
    deepseek_api_key: Optional[str] = None
    deepseek_base_url: str = "https://api.deepseek.com"
    gemini_api_key: Optional[str] = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    anthropic_api_key: Optional[str] = None
    anthropic_base_url: str = "https://api.anthropic.com"
    groq_api_key: Optional[str] = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    openrouter_api_key: Optional[str] = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    mistral_api_key: Optional[str] = None
    mistral_base_url: str = "https://api.mistral.ai/v1"
    polza_api_key: Optional[str] = None
    polza_base_url: str = "https://polza.ai/api/v1"
    ollama_base_url: str = "http://localhost:11434/v1"

    # --- Прочее ---
    temp_dir: str = "./data/tmp"
    backup_dir: str = "./backups"

    @property
    def notify_target(self) -> int:
        """Куда отправлять уведомления владельцу."""
        return self.notify_chat_id or self.owner_id

    @property
    def is_configured(self) -> bool:
        """Есть ли хотя бы один AI-ключ в окружении."""
        return bool(
            self.polza_api_key
            or self.openai_api_key
            or self.deepseek_api_key
            or self.gemini_api_key
            or self.anthropic_api_key
            or self.groq_api_key
            or self.openrouter_api_key
            or self.mistral_api_key
        )

    def credits_for_usd(self, usd: Decimal) -> Decimal:
        """Перевод USD в NEXUS Credits (NC)."""
        if usd <= 0:
            return Decimal("0")
        return (usd / self.usd_per_credit).quantize(Decimal("0.001"))

    def price_stars_for(self, plan: str) -> int:
        """Цена тарифа в Telegram Stars (TRIAL всегда 9 по соглашению)."""
        plan = (plan or "").lower()
        if plan == "trial":
            return self.trial_price_stars
        if plan == "premium":
            return self.premium_price_stars
        if plan == "pro":
            return self.pro_price_stars
        return 0


@lru_cache
def get_settings() -> Settings:
    """Единый экземпляр настроек (кэшируется)."""
    return Settings()


def reset_settings_cache() -> None:
    """Сброс кэша настроек (используется в тестах)."""
    get_settings.cache_clear()

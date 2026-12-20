"""Учёт фактического использования: статистика запросов и агрегаты."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Optional

from app.database.models import AIModel, User

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession


def _update_model_avg(model: AIModel, latency_ms: Optional[float]) -> None:
    """Скользящее среднее время ответа модели (не денежное поле)."""
    if latency_ms is None:
        return
    if model.avg_latency_ms is None or model.requests_total <= 1:
        model.avg_latency_ms = float(latency_ms)
    else:
        n = model.requests_total
        model.avg_latency_ms = (
            model.avg_latency_ms * (n - 1) + float(latency_ms)
        ) / n


async def record_success(
    session: "AsyncSession",
    *,
    user: Optional[User],
    model: Optional[AIModel],
    kind: str,
    latency_ms: Optional[float],
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: Decimal = Decimal("0"),
    credits: Decimal = Decimal("0"),
    plan_at: Optional[str] = None,
) -> None:
    from app.database.repositories import stats as stats_repo

    await stats_repo.record_request(
        session,
        user_id=user.telegram_id if user else None,
        model_slug=model.slug if model else None,
        provider_id=model.provider_id if model else None,
        kind=kind,
        status="ok",
        latency_ms=latency_ms,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        credits=credits,
        plan_at=plan_at,
    )
    if model is not None:
        model.requests_total += 1
        model.status = "ok"
        model.last_error = None
        _update_model_avg(model, latency_ms)
        model.last_used_at = datetime.utcnow()
    if user is not None:
        user.requests_total += 1
        user.tokens_in_total += int(tokens_in)
        user.tokens_out_total += int(tokens_out)
        if kind == "image":
            user.images_total += 1
        elif kind == "video":
            user.videos_total += 1
        elif kind in {"audio", "music", "sounds", "tts", "stt"}:
            user.audio_total += 1
    await session.flush()


async def record_error(
    session: "AsyncSession",
    *,
    user: Optional[User],
    model: Optional[AIModel],
    kind: str,
    latency_ms: Optional[float] = None,
    error_kind: str = "unknown",
    plan_at: Optional[str] = None,
) -> None:
    from app.database.repositories import stats as stats_repo

    await stats_repo.record_request(
        session,
        user_id=user.telegram_id if user else None,
        model_slug=model.slug if model else None,
        provider_id=model.provider_id if model else None,
        kind=kind,
        status="error",
        latency_ms=latency_ms,
        error_kind=error_kind,
        plan_at=plan_at,
    )
    if model is not None:
        model.errors_total += 1
        model.last_error = error_kind
        if kind != "model_check" and error_kind in {"unavailable", "auth", "quota"}:
            from app.database.models import ModelStatus

            model.status = (
                ModelStatus.QUOTA.value
                if error_kind == "quota"
                else ModelStatus.DOWN.value
            )
    await session.flush()

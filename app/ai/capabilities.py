"""Возможности моделей (capabilities) и правила доступа."""

from __future__ import annotations

from typing import Iterable

# Разделитель в поле capabilities/allowed_plans — запятая
SEP = ","


def parse_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip().lower() for part in value.split(SEP) if part.strip()]


def capabilities_of(model) -> set[str]:
    return set(parse_list(getattr(model, "capabilities", "")))


def supports(model, capability: str) -> bool:
    return capability.lower() in capabilities_of(model)


def has_vision(model) -> bool:
    return supports(model, "vision")


def allowed_plans_of(model) -> set[str]:
    return set(parse_list(getattr(model, "allowed_plans", "")))


def plan_allowed(model, plan: str) -> bool:
    """Модель доступна тарифу (OWNER — всегда)."""
    if plan == "owner":
        return True
    plans = allowed_plans_of(model)
    if not plans:  # пусто = всем тарифам
        return True
    return plan in plans


def free_plan_access(model, plan: str) -> bool:
    """FREE получает только бесплатные модели."""
    if plan != "free":
        return True
    return bool(getattr(model, "is_free", False))


def can_use(model, plan: str) -> bool:
    return plan_allowed(model, plan) and free_plan_access(model, plan)


def detect_task(text: str) -> str:
    """Грубое определение типа задачи для AUTO-выбора модели."""
    lowered = (text or "").lower()
    code_markers = ("```", "def ", "class ", "import ", "python", "ошибк",
                    "код", "функци", "баг", "stack trace", "sql", "regex")
    math_markers = ("сколько будет", "реши", "уравнен", "интеграл", "производн",
                    "матриц", "вероят", "посчитай", "calc")
    translate_markers = ("переведи", "перевод", "translate", "на английский",
                         "на русский", "на польский")
    if any(m in lowered for m in code_markers):
        return "code"
    if any(m in lowered for m in math_markers):
        return "math"
    if any(m in lowered for m in translate_markers):
        return "translation"
    return "chat"


def describe(model) -> str:
    """Человекочитаемое описание возможностей модели."""
    caps = capabilities_of(model)
    parts = []
    if "text" in caps:
        parts.append("текст")
    if "vision" in caps:
        parts.append("изображения")
    return ", ".join(parts) or "—"

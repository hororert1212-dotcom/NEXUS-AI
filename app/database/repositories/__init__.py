"""Репозитории доступа к данным."""

from app.database.repositories import dialogs, payments, stats, tickets, users

__all__ = ["dialogs", "payments", "stats", "tickets", "users"]

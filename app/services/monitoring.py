"""Мониторинг системы: реальные показатели без выдуманных значений.

Если данных нет — возвращается None и интерфейс показывает «Нет данных».
"""

from __future__ import annotations

import shutil
import subprocess
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Optional

import psutil
from sqlalchemy import Integer, func, select

from app.database.models import RequestStat, SupportTicket, User, SubStatus, Subscription

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncSession

START_TIME: float = time.time()
TELEGRAM_LATENCY_MS: Optional[float] = None  # обновляется планировщиком


def set_telegram_latency(ms: Optional[float]) -> None:
    global TELEGRAM_LATENCY_MS
    TELEGRAM_LATENCY_MS = ms


def process_stats() -> dict:
    """CPU, RAM, диск, память процесса."""
    process = psutil.Process()
    with process.oneshot():
        mem = process.memory_info()
        proc_cpu = process.cpu_percent(interval=0.0)
    disk = shutil.disk_usage(".")
    vm = psutil.virtual_memory()
    return {
        "uptime_s": time.time() - START_TIME,
        "last_start": datetime.utcfromtimestamp(START_TIME),
        "cpu_percent": psutil.cpu_percent(interval=0.0),
        "proc_cpu_percent": proc_cpu,
        "ram_total_mb": vm.total // (1024 * 1024),
        "ram_used_mb": vm.used // (1024 * 1024),
        "ram_percent": vm.percent,
        "proc_rss_mb": mem.rss // (1024 * 1024),
        "disk_total_gb": round(disk.total / (1024 ** 3), 1),
        "disk_used_gb": round(disk.used / (1024 ** 3), 1),
        "disk_percent": round(disk.used / disk.total * 100, 1),
        "telegram_latency_ms": TELEGRAM_LATENCY_MS,
    }


def gpu_info() -> Optional[dict]:
    """GPU через nvidia-smi, если доступен. Иначе None («Нет данных»)."""
    binary = shutil.which("nvidia-smi")
    if not binary:
        return None
    try:
        out = subprocess.run(
            [
                binary,
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            timeout=5,
            text=True,
            check=False,
        )
        if out.returncode != 0 or not out.stdout.strip():
            return None
        line = out.stdout.strip().splitlines()[0]
        name, util, mem_used, mem_total, temp = [p.strip() for p in line.split(",")]
        return {
            "name": name,
            "util_percent": float(util),
            "mem_used_mb": int(mem_used),
            "mem_total_mb": int(mem_total),
            "temp_c": float(temp),
        }
    except Exception:  # noqa: BLE001
        return None


async def db_latency_ms(session: "AsyncSession") -> Optional[float]:
    """Задержка ответа базы данных (SELECT 1)."""
    start = time.perf_counter()
    try:
        await session.execute(select(func.count(User.telegram_id)))
        return round((time.perf_counter() - start) * 1000, 2)
    except Exception:  # noqa: BLE001
        return None


async def user_stats(session: "AsyncSession") -> dict:
    now = datetime.utcnow()

    async def count_since(since: Optional[datetime]) -> int:
        stmt = select(func.count(User.telegram_id))
        if since is not None:
            stmt = stmt.where(User.last_active_at >= since)
        return int((await session.execute(stmt)).scalar() or 0)

    total = await count_since(None)
    new_today = int((await session.execute(
        select(func.count(User.telegram_id)).where(User.created_at >= datetime(now.year, now.month, now.day))
    )).scalar() or 0)
    return {
        "total": total,
        "active_5m": await count_since(now - timedelta(minutes=5)),
        "active_30m": await count_since(now - timedelta(minutes=30)),
        "active_24h": await count_since(now - timedelta(hours=24)),
        "active_7d": await count_since(now - timedelta(days=7)),
        "new_today": new_today,
    }


async def request_stats(session: "AsyncSession") -> dict:
    """Агрегаты производительности за 24 часа."""
    since = datetime.utcnow() - timedelta(hours=24)
    total, ok, avg_lat = (
        await session.execute(
            select(
                func.count(RequestStat.id),
                func.sum(func.cast(RequestStat.status == "ok", Integer())),
                func.avg(RequestStat.latency_ms),
            ).where(RequestStat.created_at >= since)
        )
    ).one()
    total = int(total or 0)
    ok = int(ok or 0)
    hours = 24
    return {
        "total_24h": total,
        "ok_24h": ok,
        "errors_24h": total - ok,
        "success_rate": round(ok / total * 100, 1) if total else None,
        "avg_latency_ms": round(float(avg_lat), 1) if avg_lat else None,
        "per_hour": round(total / hours, 2),
        "per_min": round(total / (hours * 60), 3),
    }


async def queue_stats(session: "AsyncSession") -> dict:
    from app.services.queue import task_queue

    return task_queue.stats()


async def full_monitoring(session: "AsyncSession") -> dict:
    """Полный снимок мониторинга для админ-панели."""
    from app.database.repositories import stats as stats_repo

    percentiles = await stats_repo.latency_percentiles(
        session, since=datetime.utcnow() - timedelta(hours=24)
    )
    pending_tickets = int(
        (
            await session.execute(
                select(func.count(SupportTicket.id)).where(
                    SupportTicket.status.in_(["new", "accepted", "in_progress"])
                )
            )
        ).scalar()
        or 0
    )
    return {
        "process": process_stats(),
        "gpu": gpu_info(),
        "users": await user_stats(session),
        "requests": await request_stats(session),
        "latency": percentiles,
        "queue": await queue_stats(session),
        "db_latency_ms": await db_latency_ms(session),
        "pending_tickets": pending_tickets,
    }

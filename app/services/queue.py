"""Очередь генераций с приоритетами по тарифам.

Приоритеты: OWNER > PRO > PREMIUM > TRIAL > FREE.
Ограничивает число одновременных задач и активных генераций
на пользователя, показывает позицию в очереди.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

PLAN_PRIORITY: dict[str, int] = {
    "owner": 0,
    "pro": 1,
    "premium": 2,
    "trial": 3,
    "free": 4,
}

DEFAULT_MAX_CONCURRENT = 3
DEFAULT_MAX_PER_USER = 2


@dataclass
class QueueTask:
    task_id: int
    user_id: int
    plan: str
    kind: str
    created_at: float = field(default_factory=time.time)
    future: Optional[asyncio.Future] = None


class TaskQueue:
    """Очередь с выбором следующей допустимой задачи и честной отменой."""

    def __init__(self, max_concurrent: int = DEFAULT_MAX_CONCURRENT,
                 max_per_user: int = DEFAULT_MAX_PER_USER):
        if max_concurrent < 1 or max_per_user < 1:
            raise ValueError("Пределы очереди должны быть положительными")
        self.max_concurrent = max_concurrent
        self.max_per_user = max_per_user
        self._counter = itertools.count(1)
        self._tasks: dict[int, QueueTask] = {}
        self._pending: dict[int, tuple[int, int, QueueTask, Callable[[], Awaitable[Any]]]] = {}
        self._active_by_user: dict[int, int] = {}
        self._running: dict[int, asyncio.Future] = {}
        self._workers: list[asyncio.Task] = []
        self._wake = asyncio.Event()
        self._started = False
        self._closed = False
        self.completed = 0
        self.failed = 0

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._closed = False
        for i in range(self.max_concurrent):
            self._workers.append(asyncio.create_task(self._worker(i), name=f"queue-worker-{i}"))

    async def stop(self) -> None:
        self._closed = True
        for qt in self._tasks.values():
            if qt.future is not None and not qt.future.done():
                qt.future.cancel()
        for task in self._running.values():
            task.cancel()
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        self._tasks.clear()
        self._pending.clear()
        self._running.clear()
        self._active_by_user.clear()
        self._wake.clear()
        self._started = False

    def _priority(self, plan: str) -> int:
        return PLAN_PRIORITY.get((plan or "free").lower(), 4)

    async def submit(self, coro_factory: Callable[[], Awaitable[Any]], *, user_id: int,
                     plan: str = "free", kind: str = "generation") -> QueueTask:
        if not self._started:
            await self.start()
        if self._closed:
            raise RuntimeError("Очередь закрывается")
        task_id = next(self._counter)
        qt = QueueTask(task_id=task_id, user_id=user_id, plan=plan, kind=kind)
        qt.future = asyncio.get_running_loop().create_future()
        self._tasks[task_id] = qt
        self._pending[task_id] = (self._priority(plan), task_id, qt, coro_factory)
        self._wake.set()
        return qt

    def position(self, task_id: int) -> Optional[int]:
        if task_id not in self._tasks:
            return None
        if task_id not in self._pending:
            return 0
        ordered = sorted(self._pending.values(), key=lambda entry: entry[:2])
        return next(i for i, entry in enumerate(ordered, 1) if entry[1] == task_id)

    def active_for_user(self, user_id: int) -> int:
        return self._active_by_user.get(user_id, 0)

    def stats(self) -> dict:
        return {"queue_size": len(self._pending), "active": sum(self._active_by_user.values()),
                "max_concurrent": self.max_concurrent, "completed": self.completed, "failed": self.failed}

    async def _worker(self, index: int) -> None:
        while not self._closed:
            # Не задерживаем весь пул задачей пользователя, уже занявшего свой лимит.
            entry = next((item for item in sorted(self._pending.values(), key=lambda item: item[:2])
                          if self.active_for_user(item[2].user_id) < self.max_per_user), None)
            if entry is None:
                self._wake.clear()
                await self._wake.wait()
                continue
            _, task_id, qt, factory = entry
            self._pending.pop(task_id, None)
            self._active_by_user[qt.user_id] = self.active_for_user(qt.user_id) + 1
            try:
                running = asyncio.ensure_future(factory())
                self._running[task_id] = running
                result = await running
                if qt.future is not None and not qt.future.done():
                    qt.future.set_result(result)
                    self.completed += 1
            except asyncio.CancelledError:
                if qt.future is not None and not qt.future.done():
                    qt.future.cancel()
                if self._closed:
                    raise
            except Exception as exc:  # noqa: BLE001
                self.failed += 1
                if qt.future is not None and not qt.future.done():
                    qt.future.set_exception(exc)
            finally:
                self._running.pop(task_id, None)
                self._tasks.pop(task_id, None)
                left = self._active_by_user.get(qt.user_id, 1) - 1
                if left <= 0:
                    self._active_by_user.pop(qt.user_id, None)
                else:
                    self._active_by_user[qt.user_id] = left
                self._wake.set()

    async def cancel(self, task_id: int) -> bool:
        qt = self._tasks.get(task_id)
        if qt is None:
            return False
        if task_id in self._pending:
            self._pending.pop(task_id, None)
            self._tasks.pop(task_id, None)
        else:
            running = self._running.get(task_id)
            if running is not None:
                running.cancel()
        if qt.future is not None and not qt.future.done():
            qt.future.cancel()
        self._wake.set()
        return True


# Глобальная очередь приложения
task_queue = TaskQueue()

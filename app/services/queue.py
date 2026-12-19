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
    """Асинхронная очередь с приоритетами и пулом воркеров."""

    def __init__(
        self,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        max_per_user: int = DEFAULT_MAX_PER_USER,
    ):
        self.max_concurrent = max_concurrent
        self.max_per_user = max_per_user
        self._queue: asyncio.PriorityQueue = asyncio.PriorityQueue()
        self._counter = itertools.count(1)
        self._tasks: dict[int, QueueTask] = {}
        # Отражение содержимого очереди для позиций (без доступа к приватным полям asyncio)
        self._pending: dict[int, tuple[int, int]] = {}
        self._active_by_user: dict[int, int] = {}
        self._workers: list[asyncio.Task] = []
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
            worker = asyncio.create_task(self._worker(i), name=f"queue-worker-{i}")
            self._workers.append(worker)

    async def stop(self) -> None:
        self._closed = True
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        self._started = False

    def _priority(self, plan: str) -> int:
        return PLAN_PRIORITY.get((plan or "free").lower(), 4)

    async def submit(
        self,
        coro_factory: Callable[[], Awaitable[Any]],
        *,
        user_id: int,
        plan: str = "free",
        kind: str = "generation",
    ) -> QueueTask:
        """Ставит задачу в очередь; возвращает объект задачи."""
        if not self._started:
            await self.start()
        task_id = next(self._counter)
        qt = QueueTask(task_id=task_id, user_id=user_id, plan=plan, kind=kind)
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        qt.future = future
        self._tasks[task_id] = qt
        # Чем выше приоритет (меньше число) — тем раньше
        priority = self._priority(plan)
        await self._queue.put((priority, task_id, qt, coro_factory))
        self._pending[task_id] = (priority, task_id)
        return qt

    def position(self, task_id: int) -> Optional[int]:
        """Позиция задачи в очереди (1 = следующая к выполнению)."""
        if task_id not in self._tasks:
            return None
        pending = sorted(
            (tid for tid in self._pending if tid in self._tasks),
            key=lambda tid: self._pending[tid],
        )
        if task_id not in pending:
            return 0  # уже выполняется
        return pending.index(task_id) + 1

    def active_for_user(self, user_id: int) -> int:
        return self._active_by_user.get(user_id, 0)

    def stats(self) -> dict:
        return {
            "queue_size": self._queue.qsize(),
            "active": sum(self._active_by_user.values()),
            "max_concurrent": self.max_concurrent,
            "completed": self.completed,
            "failed": self.failed,
        }

    async def _worker(self, index: int) -> None:
        while not self._closed:
            try:
                priority, task_id, qt, coro_factory = await self._queue.get()
            except asyncio.CancelledError:
                break
            self._pending.pop(task_id, None)
            if qt.task_id not in self._tasks:
                continue  # отменена
            # Контроль активных задач на пользователя
            current = self._active_by_user.get(qt.user_id, 0)
            if current >= self.max_per_user:
                # возвращаем в конец очереди своего приоритета
                await asyncio.sleep(0.5)
                await self._queue.put((priority + 100, task_id, qt, coro_factory))
                self._pending[task_id] = (priority + 100, task_id)
                continue
            self._active_by_user[qt.user_id] = current + 1
            try:
                result = await coro_factory()
                if qt.future is not None and not qt.future.done():
                    qt.future.set_result(result)
                self.completed += 1
            except asyncio.CancelledError:
                if qt.future is not None and not qt.future.done():
                    qt.future.cancel()
                break
            except Exception as exc:  # noqa: BLE001
                self.failed += 1
                if qt.future is not None and not qt.future.done():
                    qt.future.set_exception(exc)
            finally:
                self._tasks.pop(qt.task_id, None)
                left = self._active_by_user.get(qt.user_id, 1) - 1
                if left <= 0:
                    self._active_by_user.pop(qt.user_id, None)
                else:
                    self._active_by_user[qt.user_id] = left
                self._queue.task_done()

    async def cancel(self, task_id: int) -> bool:
        qt = self._tasks.pop(task_id, None)
        self._pending.pop(task_id, None)
        if qt is None:
            return False
        if qt.future is not None and not qt.future.done():
            qt.future.cancel()
        return True


# Глобальная очередь приложения
task_queue = TaskQueue()

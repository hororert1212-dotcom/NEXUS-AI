"""Очередь проверяется без запуска платных генераций."""
import asyncio

import pytest
from app.services.queue import TaskQueue


async def test_blocked_user_does_not_block_other_users():
    queue = TaskQueue(max_concurrent=2, max_per_user=1)
    release, entered = asyncio.Event(), asyncio.Event()
    async def slow():
        entered.set()
        await release.wait()
        return 'one'
    first = await queue.submit(slow, user_id=1, plan='owner')
    await asyncio.wait_for(entered.wait(), 1)
    second = await queue.submit(lambda: asyncio.sleep(0, result='two'), user_id=1, plan='owner')
    third = await queue.submit(lambda: asyncio.sleep(0, result='three'), user_id=2, plan='free')
    assert await asyncio.wait_for(third.future, 1) == 'three'
    assert not second.future.done()
    release.set()
    assert await first.future == 'one'
    assert await asyncio.wait_for(second.future, 1) == 'two'
    await queue.stop()


async def test_cancel_running_and_pending_does_not_kill_worker():
    queue = TaskQueue(max_concurrent=1)
    entered, cancelled = asyncio.Event(), asyncio.Event()
    async def slow():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
    first = await queue.submit(slow, user_id=1)
    await entered.wait()
    pending = await queue.submit(lambda: asyncio.sleep(0), user_id=2)
    assert await queue.cancel(pending.task_id) and pending.future.cancelled()
    assert await queue.cancel(first.task_id) and first.future.cancelled()
    await asyncio.wait_for(cancelled.wait(), 1)
    third = await queue.submit(lambda: asyncio.sleep(0, result=3), user_id=3)
    assert await asyncio.wait_for(third.future, 1) == 3
    await queue.stop()


async def test_stop_cancels_waiting_and_running_then_restart():
    queue = TaskQueue(max_concurrent=1)
    entered = asyncio.Event()
    async def slow():
        entered.set()
        await asyncio.Event().wait()
    first = await queue.submit(slow, user_id=1)
    await entered.wait()
    pending = await queue.submit(lambda: asyncio.sleep(0), user_id=2)
    await queue.stop()
    assert first.future.cancelled() and pending.future.cancelled()
    assert queue.stats()['queue_size'] == queue.stats()['active'] == 0
    after = await queue.submit(lambda: asyncio.sleep(0, result='ok'), user_id=3)
    assert await asyncio.wait_for(after.future, 1) == 'ok'
    await queue.stop()


def test_queue_rejects_invalid_limits():
    with pytest.raises(ValueError):
        TaskQueue(max_concurrent=0)


async def test_pending_tasks_follow_plan_priority():
    queue = TaskQueue(max_concurrent=1)
    release, entered = asyncio.Event(), asyncio.Event()
    order = []
    async def first():
        entered.set()
        await release.wait()
    async def mark(name):
        order.append(name)
    running = await queue.submit(first, user_id=1)
    await entered.wait()
    free = await queue.submit(lambda: mark('free'), user_id=2, plan='free')
    owner = await queue.submit(lambda: mark('owner'), user_id=3, plan='owner')
    assert queue.position(owner.task_id) == 1 and queue.position(free.task_id) == 2
    release.set()
    await running.future
    await asyncio.wait_for(asyncio.gather(free.future, owner.future), 1)
    assert order == ['owner', 'free']
    await queue.stop()


async def test_factory_may_return_a_future():
    queue = TaskQueue(max_concurrent=1)
    loop = asyncio.get_running_loop()
    done = loop.create_future()
    done.set_result('готово')
    item = await queue.submit(lambda: done, user_id=1)
    assert await asyncio.wait_for(item.future, 1) == 'готово'
    await queue.stop()

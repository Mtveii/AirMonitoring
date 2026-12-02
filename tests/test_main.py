import asyncio

from main import _run_concurrently


async def test_stop_event_cancels_infinite_workers() -> None:
    finished: list[str] = []
    stop = asyncio.Event()

    async def worker() -> None:
        try:
            while True:
                await asyncio.sleep(0.01)
        finally:
            finished.append("stopped")

    task = asyncio.create_task(_run_concurrently(stop, worker()))
    await asyncio.sleep(0.05)
    stop.set()
    await task

    assert finished == ["stopped"]


async def test_normal_completion_does_not_stop_other_workers() -> None:
    stop = asyncio.Event()

    async def instant() -> None:
        return None

    async def worker() -> None:
        await stop.wait()

    task = asyncio.create_task(_run_concurrently(stop, instant(), worker()))
    await asyncio.sleep(0.05)
    assert not task.done()
    stop.set()
    await task

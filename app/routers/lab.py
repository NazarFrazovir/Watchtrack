"""ЛР3: синтетичне навантаження для експериментів з балансуванням.

GET /api/v1/lab/work?cpu_ms=10&io_ms=0&slow_instance=api-3&slow_ms=200

* cpu_ms        — «спалити» CPU: блокує event loop, як справжній CPU-bound обробник
                  (один процес обслуговує ≈1000/cpu_ms запитів/с — видно ефект масштабування);
* io_ms         — асинхронне очікування (імітація запиту до зовнішнього сервісу);
* slow_instance / slow_ms — додаткова затримка лише на вказаному інстансі
                  (асиметричне навантаження без перезапуску контейнерів).

Увімкнено лише при ENABLE_LAB_ENDPOINTS=true. Жодного стану не зберігає.
"""

import asyncio
import time
from typing import Annotated

from fastapi import APIRouter, Query

from app.config import get_settings

router = APIRouter(prefix="/lab", tags=["lab (ЛР3, синтетичне навантаження)"])


def _burn_cpu(ms: int) -> None:
    deadline = time.perf_counter() + ms / 1000
    x = 0
    while time.perf_counter() < deadline:
        x += 1


@router.get("/work", summary="Синтетичний запит із заданим CPU/IO-навантаженням")
async def work(
    cpu_ms: Annotated[int, Query(ge=0, le=1000)] = 0,
    io_ms: Annotated[int, Query(ge=0, le=10_000)] = 0,
    slow_instance: Annotated[str | None, Query(max_length=64)] = None,
    slow_ms: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> dict:
    instance = get_settings().instance_id
    started = time.perf_counter()
    if cpu_ms:
        _burn_cpu(cpu_ms)
    delay = io_ms + (slow_ms if slow_instance == instance else 0)
    if delay:
        await asyncio.sleep(delay / 1000)
    return {
        "instance": instance,
        "cpu_ms": cpu_ms,
        "io_ms": io_ms,
        "slowed": slow_instance == instance and slow_ms > 0,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }

"""Мінімальний HTTP-клієнт на стандартній бібліотеці для демонстраційних скриптів.

Без сторонніх залежностей — скрипти однаково запускаються в контейнері (Mac і Windows)
або локально будь-яким Python 3.12+.
"""

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

LB_URL = os.getenv("LB_URL", "http://localhost:8000")
API1_URL = os.getenv("API1_URL", "http://localhost:8001")
API2_URL = os.getenv("API2_URL", "http://localhost:8002")
API3_URL = os.getenv("API3_URL", "http://localhost:8003")

# Кольори вимикаються змінною NO_COLOR (для старих консолей Windows без підтримки ANSI).
if os.getenv("NO_COLOR"):
    GREEN = RED = YELLOW = DIM = BOLD = RESET = ""
else:
    GREEN, RED, YELLOW, DIM, BOLD, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[1m", "\033[0m"


@dataclass
class Reply:
    status: int
    body: Any
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def instance(self) -> str:
        return self.headers.get("x-instance-id", "—")


class NetworkError(Exception):
    """Інстанс недоступний (з'єднання відхилено / обірвано / таймаут)."""


def request(
    method: str, url: str, body: Any = None, token: str | None = None, timeout: float = 10.0
) -> Reply:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return _reply(resp.status, resp.read(), resp.headers)
    except urllib.error.HTTPError as err:
        return _reply(err.code, err.read(), err.headers)
    except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as err:
        raise NetworkError(str(err)) from err


def _reply(status: int, raw: bytes, headers: Any) -> Reply:
    try:
        body = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        body = raw.decode(errors="replace")
    return Reply(status=status, body=body, headers={k.lower(): v for k, v in headers.items()})

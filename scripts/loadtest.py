"""Навантажувальний тест через балансувальник (ЛР3).

Асинхронний HTTP/1.1-клієнт з keep-alive на стандартній бібліотеці — без k6/JMeter,
однаково працює в контейнері на Mac і Windows. Рахує RPS, перцентилі затримки,
коди відповідей і розподіл запитів по інстансах (заголовок X-Instance-ID).

Приклади:
    # 2000 запитів, 32 паралельних з'єднання
    docker compose run --rm tester scripts.loadtest -n 2000 -c 32

    # 60 секунд з поточною статистикою щосекунди (для демонстрації відмови вузла)
    docker compose run --rm tester scripts.loadtest --duration 60 --live

    # інший сценарій навантаження
    docker compose run --rm tester scripts.loadtest --path "/api/v1/titles/1" -n 3000

    # ЛР4: той самий сценарій в обхід кешу (порівняння «з кешем / без кешу»)
    docker compose run --rm tester scripts.loadtest --path "/api/v1/titles/1" -H "X-Cache-Bypass: 1"
"""

import argparse
import asyncio
import json
import multiprocessing as mp
import os
import statistics
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from urllib.parse import urlsplit

DEFAULT_URL = os.getenv("LB_URL", "http://localhost:8000")


@dataclass
class Sample:
    started: float  # секунда від старту тесту
    latency_ms: float
    status: int  # 0 — мережева помилка
    instance: str
    cache: str = "—"  # ЛР4: значення заголовка X-Cache (HIT / MISS / BYPASS)


@dataclass
class Result:
    samples: list[Sample] = field(default_factory=list)
    wall_seconds: float = 0.0

    @property
    def ok(self) -> list[Sample]:
        return [s for s in self.samples if 200 <= s.status < 400]

    def summary(self) -> dict:
        lat = sorted(s.latency_ms for s in self.ok) or [0.0]
        codes = Counter(s.status for s in self.samples)
        per_instance: dict[str, list[float]] = defaultdict(list)
        for s in self.ok:
            per_instance[s.instance].append(s.latency_ms)
        total_ok = len(self.ok) or 1
        cache = Counter(s.cache for s in self.ok if s.cache != "—")
        return {
            "requests": len(self.samples),
            "ok": len(self.ok),
            "errors_5xx": sum(v for k, v in codes.items() if k >= 500),
            "errors_network": codes.get(0, 0),
            "codes": dict(sorted(codes.items())),
            "rps": round(len(self.ok) / self.wall_seconds, 1) if self.wall_seconds else 0,
            "p50": round(percentile(lat, 50), 1),
            "p90": round(percentile(lat, 90), 1),
            "p95": round(percentile(lat, 95), 1),
            "p99": round(percentile(lat, 99), 1),
            "max": round(lat[-1], 1),
            "mean": round(statistics.fmean(lat), 1),
            "instances": {
                name: {
                    "count": len(v),
                    "share": round(len(v) / total_ok * 100, 1),
                    "mean_ms": round(statistics.fmean(v), 1),
                }
                for name, v in sorted(per_instance.items())
            },
            "cache": dict(sorted(cache.items())),
        }


def percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    k = (len(sorted_values) - 1) * pct / 100
    lo, hi = int(k), min(int(k) + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)


# --------------------------------- HTTP-клієнт ---------------------------------------


class Connection:
    def __init__(self, host: str, port: int, extra_headers: str = "") -> None:
        self.host, self.port = host, port
        self.extra_headers = extra_headers
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None

    async def request(self, path: str, timeout: float) -> tuple[int, str, str]:
        if self.writer is None:
            self.reader, self.writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), timeout
            )
        req = (
            f"GET {path} HTTP/1.1\r\nHost: {self.host}\r\nConnection: keep-alive\r\n{self.extra_headers}\r\n"
        )
        self.writer.write(req.encode())
        head = await asyncio.wait_for(self.reader.readuntil(b"\r\n\r\n"), timeout)
        lines = head.decode("latin-1").split("\r\n")
        status = int(lines[0].split()[1])
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        length = int(headers.get("content-length", "0"))
        if length:
            await asyncio.wait_for(self.reader.readexactly(length), timeout)
        if headers.get("connection", "").lower() == "close":
            self.close()
        return status, headers.get("x-instance-id", "—"), headers.get("x-cache", "—")

    def close(self) -> None:
        if self.writer is not None:
            self.writer.close()
        self.reader = self.writer = None


async def _run_async(
    url: str,
    paths: list[str],
    requests: int,
    duration: float,
    concurrency: int,
    timeout: float,
    t0: float,
    live_queue,
    extra_headers: str = "",
) -> list[Sample]:
    parts = urlsplit(url)
    host, port = parts.hostname, parts.port or 80
    samples: list[Sample] = []
    issued = 0
    deadline = t0 + duration if duration else None

    def next_path() -> str | None:
        nonlocal issued
        if deadline is not None:
            if time.perf_counter() >= deadline:
                return None
        elif issued >= requests:
            return None
        issued += 1
        return paths[issued % len(paths)]

    async def worker() -> None:
        conn = Connection(host, port, extra_headers)
        while (path := next_path()) is not None:
            start = time.perf_counter()
            try:
                status, instance, cache = await conn.request(path, timeout)
            except (TimeoutError, OSError, asyncio.IncompleteReadError, ValueError, IndexError):
                conn.close()
                status, instance, cache = 0, "—", "—"
            sample = Sample(start - t0, (time.perf_counter() - start) * 1000, status, instance, cache)
            samples.append(sample)
            if live_queue is not None:
                live_queue.put((sample.started, sample.status, sample.instance))
        conn.close()

    await asyncio.gather(*(worker() for _ in range(concurrency)))
    return samples


def _process_entry(args: tuple) -> list[Sample]:
    return asyncio.run(_run_async(*args))


def run(
    url: str = DEFAULT_URL,
    paths: list[str] | tuple[str, ...] = ("/api/v1/lab/work?cpu_ms=5",),
    requests: int = 1000,
    duration: float = 0,
    concurrency: int = 16,
    procs: int = 1,
    timeout: float = 10.0,
    live: bool = False,
    headers: list[str] | tuple[str, ...] = (),
) -> Result:
    """Запускає тест у `procs` процесах (обхід GIL при великому RPS)."""
    paths = [p if p.startswith("/") else "/" + p for p in paths]
    procs = max(1, min(procs, concurrency))
    per_proc_conc = [concurrency // procs + (1 if i < concurrency % procs else 0) for i in range(procs)]
    per_proc_req = [requests // procs + (1 if i < requests % procs else 0) for i in range(procs)]

    manager = mp.Manager() if live else None
    queue = manager.Queue() if manager else None
    t0 = time.perf_counter()
    extra = "".join(f"{h.strip()}\r\n" for h in headers if ":" in h)
    jobs = [
        (url, paths, per_proc_req[i], duration, per_proc_conc[i], timeout, t0, queue, extra)
        for i in range(procs)
    ]

    if procs == 1 and not live:
        samples = _process_entry(jobs[0])
    else:
        with mp.get_context("fork").Pool(procs) as pool:
            pending = pool.map_async(_process_entry, jobs)
            if live:
                _print_live(queue, pending)
            samples = [s for chunk in pending.get() for s in chunk]
    return Result(samples=samples, wall_seconds=time.perf_counter() - t0)


def _print_live(queue, pending) -> None:
    """Щосекундний рядок: RPS, помилки, які інстанси обслуговують трафік."""
    second, bucket = 0, Counter()
    codes = Counter()
    print(f"{'сек':>4} {'RPS':>6} {'5xx':>4} {'мережа':>6}  розподіл по інстансах")
    while not pending.ready() or not queue.empty():
        try:
            started, status, instance = queue.get(timeout=0.2)
        except Exception:  # noqa: BLE001 — порожня черга
            continue
        sec = int(started)
        if sec > second:
            _live_line(second, bucket, codes)
            second, bucket, codes = sec, Counter(), Counter()
        codes[status] += 1
        if 200 <= status < 400:
            bucket[instance] += 1
    _live_line(second, bucket, codes)


def _live_line(second: int, bucket: Counter, codes: Counter) -> None:
    errors_5xx = sum(v for k, v in codes.items() if k >= 500)
    net = codes.get(0, 0)
    dist = "  ".join(f"{k}:{v}" for k, v in sorted(bucket.items()))
    mark = "  \033[31m← помилки!\033[0m" if (errors_5xx or net) and not os.getenv("NO_COLOR") else ""
    print(f"{second:>4} {sum(bucket.values()):>6} {errors_5xx:>4} {net:>6}  {dist}{mark}", flush=True)


def print_summary(s: dict, title: str = "") -> None:
    if title:
        print(f"\n== {title} ==")
    print(
        f"Запитів: {s['requests']}  успішних: {s['ok']}  5xx: {s['errors_5xx']}  мережевих помилок: "
        f"{s['errors_network']}  коди: {s['codes']}"
    )
    print(f"Пропускна здатність: {s['rps']} запитів/с")
    print(
        f"Затримка, мс: p50={s['p50']}  p90={s['p90']}  p95={s['p95']}  p99={s['p99']}  "
        f"max={s['max']}  mean={s['mean']}"
    )
    if s.get("cache"):
        total = sum(s["cache"].values()) or 1
        print("X-Cache: " + "  ".join(f"{k}={v} ({v / total * 100:.1f}%)" for k, v in s["cache"].items()))
    print("Розподіл по інстансах:")
    for name, d in s["instances"].items():
        bar = "█" * int(d["share"] / 2)
        print(f"  {name:<8} {d['count']:>7}  {d['share']:>5}%  сер. {d['mean_ms']:>7} мс  {bar}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default=DEFAULT_URL, help=f"адреса балансувальника (за замовч. {DEFAULT_URL})")
    p.add_argument("--path", action="append", help="шлях запиту; можна кілька — чергуються")
    p.add_argument("-n", "--requests", type=int, default=2000)
    p.add_argument("-d", "--duration", type=float, default=0, help="тривалість, с (замість -n)")
    p.add_argument("-c", "--concurrency", type=int, default=16)
    p.add_argument("-p", "--procs", type=int, default=2, help="процесів-генераторів")
    p.add_argument("--live", action="store_true", help="друкувати статистику щосекунди")
    p.add_argument("--json", action="store_true", help="вивести результат як JSON")
    p.add_argument("-H", "--header", action="append", default=[], help='заголовок, напр. "X-Cache-Bypass: 1"')
    a = p.parse_args()

    paths = a.path or ["/api/v1/lab/work?cpu_ms=5"]
    target = f"{a.duration:.0f} с" if a.duration else f"{a.requests} запитів"
    if not a.json:
        print(f"Ціль: {a.url}  шляхи: {paths}  {target}, {a.concurrency} з'єднань, {a.procs} процес(и)")
    result = run(a.url, paths, a.requests, a.duration, a.concurrency, a.procs, live=a.live, headers=a.header)
    s = result.summary()
    if a.json:
        print(json.dumps(s, ensure_ascii=False, indent=2))
    else:
        print_summary(s, "Підсумок")
    return 0 if s["errors_5xx"] == 0 and s["errors_network"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

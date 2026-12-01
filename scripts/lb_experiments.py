"""ЛР3: автоматичні експерименти з балансуванням. Друкує готові Markdown-таблиці для звіту.

    docker compose run --rm tester scripts.lb_experiments            # усі експерименти (~3 хв)
    docker compose run --rm tester scripts.lb_experiments --only algorithms
    docker compose run --rm tester scripts.lb_experiments --only asymmetric
    docker compose run --rm tester scripts.lb_experiments --only scale

Експерименти:
  1. algorithms — розподіл запитів для Round Robin / Weighted RR / Least Connections / IP Hash;
  2. asymmetric  — один вузол повільний (+slow_ms): Round Robin vs Least Connections (p50…p99);
  3. scale       — пропускна здатність для 1, 2, 3 вузлів (CPU-bound і реальний DB-сценарій).

Перед стартом потрібні запущені api-1, api-2, api-3 (docker compose up -d).
Наприкінці стан балансувальника відновлюється (алгоритм з .env, усі вузли в пулі).
"""

import argparse
import asyncio
import os
import sys
import time

from scripts import lbctl, loadtest

POOL = ("api-1", "api-2", "api-3")
LIGHT = "/api/v1/lab/work?cpu_ms=2"


def db_connections() -> tuple[int, int] | None:
    """Скільки з'єднань з PostgreSQL зараз відкрито (і ліміт max_connections)."""
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        return None

    async def query() -> tuple[int, int]:
        import asyncpg

        conn = await asyncpg.connect(dsn.replace("postgresql+asyncpg://", "postgresql://"))
        try:
            used = await conn.fetchval(
                "SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend'"
            )
            limit = int(await conn.fetchval("SHOW max_connections"))
            return used, limit
        finally:
            await conn.close()

    try:
        return asyncio.run(query())
    except Exception:  # noqa: BLE001 — метрика допоміжна
        return None


def header(title: str) -> None:
    print(f"\n{'=' * 90}\n{title}\n{'=' * 90}")


def warmup() -> None:
    loadtest.run(paths=[LIGHT], requests=200, concurrency=8)


def check_pool() -> None:
    rows = {r["svname"]: r["status"] for r in lbctl.servers("be_roundrobin")}
    down = [s for s in POOL if not rows.get(s, "").startswith("UP")]
    if down:
        raise SystemExit(
            f"Вузли не в пулі: {', '.join(down)}. Запусти їх: docker compose up -d "
            f"і перевір: docker compose run --rm tester scripts.lbctl status"
        )


def exp_algorithms() -> None:
    header("Експеримент 1. Розподіл запитів різними алгоритмами (1200 запитів, 12 з'єднань)")
    rows = []
    for algo in ("roundrobin", "weighted", "leastconn", "source"):
        lbctl.set_algorithm(algo)
        s = loadtest.run(paths=[LIGHT], requests=1200, concurrency=12, procs=2).summary()
        shares = {name: s["instances"].get(name, {}).get("share", 0.0) for name in POOL}
        rows.append((algo, shares, s))
        print(f"  {algo:<11} " + "  ".join(f"{k}: {v:>5}%" for k, v in shares.items()) + f"   RPS {s['rps']}")
    print("\n| Алгоритм | api-1 | api-2 | api-3 | RPS | p95, мс | 5xx |")
    print("|---|---|---|---|---|---|---|")
    names = {
        "roundrobin": "Round Robin",
        "weighted": "Weighted RR (3:2:1)",
        "leastconn": "Least Connections",
        "source": "IP Hash (source)",
    }
    for algo, shares, s in rows:
        print(
            f"| {names[algo]} | {shares['api-1']}% | {shares['api-2']}% | {shares['api-3']}% | {s['rps']} | "
            f"{s['p95']} | {s['errors_5xx']} |"
        )


def exp_asymmetric(slow_ms: int) -> None:
    header(f"Експеримент 2. Асиметричне навантаження: api-3 повільніший на {slow_ms} мс")
    path = f"/api/v1/lab/work?io_ms=20&slow_instance=api-3&slow_ms={slow_ms}"
    print(
        f"  Запит: GET {path}\n  (усі вузли: 20 мс очікування; api-3: 20 + {slow_ms} мс) — "
        "40 з'єднань, 15 с на прогін.\n"
        "  Два режими: без ліміту на вузол (чисте порівняння алгоритмів) і з maxconn 16 (як у бойовій конфігурації)."
    )
    names = {"roundrobin": "Round Robin", "leastconn": "Least Connections"}
    rows = []
    for limit in (0, 16):
        for server in POOL:
            lbctl.set_maxconn(server, limit)
        for algo in ("roundrobin", "leastconn"):
            lbctl.set_algorithm(algo)
            s = loadtest.run(paths=[path], duration=15, concurrency=40, procs=2).summary()
            rows.append((algo, limit, s))
            share3 = s["instances"].get("api-3", {}).get("share", 0.0)
            mode = "без ліміту" if limit == 0 else f"maxconn {limit}"
            print(
                f"  {algo:<11} {mode:<11} RPS {s['rps']:>7}  p50 {s['p50']:>6}  p90 {s['p90']:>6}  "
                f"p95 {s['p95']:>6}  p99 {s['p99']:>6}  частка api-3 {share3}%"
            )
    for server in POOL:
        lbctl.set_maxconn(server, 16)
    print(
        "\n| Алгоритм | Ліміт на вузол | RPS | p50, мс | p90, мс | p95, мс | p99, мс | Частка api-1 / api-2 / api-3 |"
    )
    print("|---|---|---|---|---|---|---|---|")
    for algo, limit, s in rows:
        shares = " / ".join(f"{s['instances'].get(n, {}).get('share', 0.0)}%" for n in POOL)
        mode = "немає" if limit == 0 else f"maxconn {limit}"
        print(
            f"| {names[algo]} | {mode} | {s['rps']} | {s['p50']} | {s['p90']} | {s['p95']} | {s['p99']} | {shares} |"
        )


def exp_scale() -> None:
    header("Експеримент 3. Scale-out: 1 → 2 → 3 вузли (Least Connections, 12 с на прогін)")
    # ЛР4: /titles/{id} тепер кешується. Щоб експеримент і далі вимірював масштабування
    # роботи з БД (як у ЛР3), запити йдуть в обхід кешу (X-Cache-Bypass, лише на навчальному стенді).
    workloads = {
        "CPU-bound (lab/work?cpu_ms=10)": (["/api/v1/lab/work?cpu_ms=10"], 32, ()),
        "Каталог з БД (GET /titles/{1..10})": (
            [f"/api/v1/titles/{i}" for i in range(1, 11)],
            48,
            ("X-Cache-Bypass: 1",),
        ),
    }
    lbctl.set_algorithm("leastconn")
    table = []
    for wname, (paths, conc, headers) in workloads.items():
        base = None
        for n in (1, 2, 3):
            for i, server in enumerate(POOL):
                lbctl.set_server_state(server, "ready" if i < n else "maint")
            time.sleep(1.5)
            s = loadtest.run(paths=paths, duration=12, concurrency=conc, procs=3, headers=headers).summary()
            base = base or s["rps"] or 1
            conns = db_connections()
            table.append((wname, n, s, s["rps"] / base, conns))
            db = f"  з'єднань з БД {conns[0]}/{conns[1]}" if conns else ""
            print(
                f"  {wname:<36} {n} вузл.  RPS {s['rps']:>8}  p95 {s['p95']:>7}  p99 {s['p99']:>7}  "
                f"×{s['rps'] / base:.2f}  5xx {s['errors_5xx']}{db}"
            )
    for server in POOL:
        lbctl.set_server_state(server, "ready")
    print("\n| Сценарій | Вузлів | RPS | Прискорення | p50, мс | p95, мс | p99, мс | 5xx | З'єднань з БД |")
    print("|---|---|---|---|---|---|---|---|---|")
    for wname, n, s, speedup, conns in table:
        db = f"{conns[0]} / {conns[1]}" if conns else "—"
        print(
            f"| {wname} | {n} | {s['rps']} | ×{speedup:.2f} | {s['p50']} | {s['p95']} | {s['p99']} | "
            f"{s['errors_5xx']} | {db} |"
        )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", choices=["algorithms", "asymmetric", "scale"])
    p.add_argument("--slow-ms", type=int, default=150, help="затримка повільного вузла, мс")
    a = p.parse_args()

    check_pool()
    lbctl.command("clear counters all")
    warmup()
    try:
        if a.only in (None, "algorithms"):
            exp_algorithms()
        if a.only in (None, "asymmetric"):
            exp_asymmetric(a.slow_ms)
        if a.only in (None, "scale"):
            exp_scale()
    finally:
        lbctl.set_algorithm("default")
        for server in POOL:
            lbctl.set_server_state(server, "ready")
            lbctl.set_maxconn(server, 16)
        print("\nСтан балансувальника відновлено: алгоритм з .env, усі вузли в пулі.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

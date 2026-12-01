"""ЛР4: демонстрація розподіленого кешу — усі пункти захисту одним скриптом.

    docker compose run --rm tester scripts.cache_demo                      # hitmiss + latency + invalidation + bench
    docker compose run --rm tester scripts.cache_demo --only hitmiss       # 1. MISS → HIT → HIT з іншого інстансу
    docker compose run --rm tester scripts.cache_demo --only latency       # 2. Cold vs Hot (Markdown-таблиця)
    docker compose run --rm tester scripts.cache_demo --only invalidation  # 3. мутація → MISS зі свіжими даними
    docker compose run --rm tester scripts.cache_demo --only bench         # 4. навантаження: з кешем vs без кешу
    docker compose run --rm tester scripts.cache_demo --only fallback      # 5. після `docker stop wt-cache`

Усі запити йдуть через балансувальник (LB_URL), крім кроку «інший інстанс» — він навмисно
звертається напряму до api-1 і api-2 у внутрішній мережі, щоб показати: кеш СПІЛЬНИЙ.
Потрібно ENABLE_LAB_ENDPOINTS=true (за замовчуванням так): /lab/cache, X-Cache-Bypass.
"""

import argparse
import statistics
import sys
import time

from scripts import loadtest
from scripts.httpclient import (
    API1_URL,
    API2_URL,
    BOLD,
    DIM,
    GREEN,
    LB_URL,
    RED,
    RESET,
    YELLOW,
    NetworkError,
    Reply,
    request,
)

TITLE_ID = 1  # «Пуститися берега» — найпопулярніший серіал демо-даних
RATED_TITLE_ID = 2  # «Чорнобиль»: мало оцінок, тож зміна однієї оцінки помітна в avg_rating
API = "/api/v1"
results: list[bool] = []


# ------------------------------------ Допоміжне --------------------------------------


def get(url: str) -> tuple[Reply, float]:
    started = time.perf_counter()
    reply = request("GET", url)
    return reply, (time.perf_counter() - started) * 1000


def cache_of(r: Reply) -> str:
    return r.headers.get("x-cache", "—")


def colored(status: str) -> str:
    color = {"HIT": GREEN, "MISS": YELLOW, "BYPASS": RED}.get(status, "")
    return f"{color}{status:<6}{RESET}"


def line(n: str, what: str, r: Reply, ms: float, check: str, ok: bool) -> None:
    mark = f"{GREEN}✔{RESET}" if ok else f"{RED}✘{RESET}"
    server = r.headers.get("x-process-time-ms", "?")
    print(
        f"{n:>3}. {what:<44} → {r.instance:<6} {r.status}  X-Cache: {colored(cache_of(r))} "
        f"{ms:7.1f} мс (сервер {server:>6} мс)  {mark} {check}"
    )
    results.append(ok)


def mutation(n: str, what: str, r: Reply, note: str) -> None:
    print(f"{n:>3}. {what:<44} → {r.instance:<6} {r.status}  {DIM}{note}{RESET}")
    results.append(200 <= r.status < 300)


def flush() -> None:
    request("DELETE", f"{LB_URL}{API}/lab/cache")


def header(title: str) -> None:
    print(f"\n{BOLD}{'=' * 100}\n{title}\n{'=' * 100}{RESET}")


def instance_url(name: str) -> str:
    """Пряма адреса інстансу; якщо вона недоступна (запуск з хоста без debug) — балансувальник."""
    url = {"api-1": API1_URL, "api-2": API2_URL}[name]
    try:
        request("GET", f"{url}/health/live", timeout=1.5)
        return url
    except NetworkError:
        return LB_URL


# ------------------------------------ Сценарії ---------------------------------------


def demo_hitmiss() -> None:
    header("1. Cache Hit / Miss: перший запит іде в БД, наступні — з Redis (і на ІНШИХ інстансах)")
    flush()
    path = f"{API}/titles/{TITLE_ID}"
    print(f"{DIM}Кеш очищено (DELETE /lab/cache). Ключ: wt:v1:catalog:title:{TITLE_ID}{RESET}\n")

    r, ms = get(LB_URL + path)
    line(
        "1",
        f"GET {path} (холодний)",
        r,
        ms,
        "MISS — дані з PostgreSQL, покладено в кеш",
        cache_of(r) == "MISS",
    )
    r, ms = get(LB_URL + path)
    line("2", f"GET {path} (повторний)", r, ms, "HIT — дані з Redis, БД не чіпали", cache_of(r) == "HIT")

    for n, node in (("3", "api-1"), ("4", "api-2")):
        url = instance_url(node)
        via = "напряму" if url != LB_URL else "через LB"
        r, ms = get(url + path)
        line(
            n,
            f"GET {path} → {node} ({via})",
            r,
            ms,
            "HIT — кеш спільний для всіх вузлів",
            cache_of(r) == "HIT",
        )

    print(f"\n{DIM}Ті самі кроки для інших кешованих ендпоінтів:{RESET}")
    for path in (
        f"{API}/titles?type=series&genre=drama&sort=-year",
        f"{API}/titles/{TITLE_ID}/seasons/1",
        f"{API}/trending?days=7&limit=5",
    ):
        r1, ms1 = get(LB_URL + path)
        r2, ms2 = get(LB_URL + path)
        ok = cache_of(r1) == "MISS" and cache_of(r2) == "HIT"
        line("•", f"GET {path[:40]}", r1, ms1, "1-й запит", cache_of(r1) == "MISS")
        line("•", f"GET {path[:40]}", r2, ms2, f"2-й запит, ключ {r2.headers.get('x-cache-key', '')}", ok)

    # Нормалізація параметрів: інший порядок і регістр → той самий ключ.
    r, ms = get(LB_URL + f"{API}/titles?sort=-year&genre=Drama&type=series")
    line(
        "•",
        "GET /titles?sort=-year&genre=Drama&type=series",
        r,
        ms,
        "той самий ключ (порядок/регістр)",
        cache_of(r) == "HIT",
    )


def measure(path: str, cold: bool, n: int) -> dict:
    client, server = [], []
    for _ in range(n):
        if cold:
            flush()
        r, ms = get(LB_URL + path)
        expected = "MISS" if cold else "HIT"
        if cache_of(r) != expected:
            r, ms = get(LB_URL + path)  # рідко: ключ встиг протухнути/покласти інший запит
        client.append(ms)
        server.append(float(r.headers.get("x-process-time-ms", "0")))
    return {
        "client_p50": statistics.median(client),
        "client_mean": statistics.fmean(client),
        "server_p50": statistics.median(server),
        "server_mean": statistics.fmean(server),
    }


def demo_latency(n: int) -> None:
    header(f"2. Cold (MISS) vs Hot (HIT): по {n} запитів кожного типу, медіана")
    rows = []
    for name, path in (
        ("Сторінка тайтлу", f"{API}/titles/{TITLE_ID}"),
        ("Тренди за 7 днів", f"{API}/trending?days=7&limit=10"),
        ("Каталог з фільтром", f"{API}/titles?type=series&sort=-year"),
        ("Сезон", f"{API}/titles/{TITLE_ID}/seasons/1"),
    ):
        get(LB_URL + path)  # прогрів з'єднань і пулів
        cold = measure(path, cold=True, n=n)
        get(LB_URL + path)
        hot = measure(path, cold=False, n=n)
        rows.append((name, path, cold, hot))
        print(f"  {name:<20} cold {cold['server_p50']:7.2f} мс   hot {hot['server_p50']:6.2f} мс")

    print("\nMarkdown для README (час обробки на сервері — X-Process-Time-Ms; клієнт — повний HTTP-запит):\n")
    print("| Ендпоінт | Cold (MISS), сервер | Hot (HIT), сервер | Прискорення | Cold, клієнт | Hot, клієнт |")
    print("|---|---|---|---|---|---|")
    for name, path, cold, hot in rows:
        speed = cold["server_p50"] / hot["server_p50"] if hot["server_p50"] else 0
        print(
            f"| {name} `{path.replace(API, '')}` | {cold['server_p50']:.1f} мс | {hot['server_p50']:.1f} мс "
            f"| **×{speed:.1f}** | {cold['client_p50']:.1f} мс | {hot['client_p50']:.1f} мс |"
        )


def demo_invalidation() -> None:
    header("3. Інвалідація: після мутації наступне читання — MISS зі свіжими даними")
    path = LB_URL + f"{API}/titles/{TITLE_ID}"
    get(path)
    r, ms = get(path)
    original = r.body["description"]
    line("1", f"GET /titles/{TITLE_ID}", r, ms, "у кеші", cache_of(r) == "HIT")

    new_description = f"ЛР4: опис змінено о {time.strftime('%H:%M:%S')}"
    r = request("PATCH", path, {"description": new_description})
    mutation(
        "2",
        f"PATCH /titles/{TITLE_ID} {{description}}",
        r,
        "після COMMIT: DEL ключа + нові версії списків/трендів",
    )
    r, ms = get(path)
    fresh = r.body["description"] == new_description
    line("3", f"GET /titles/{TITLE_ID}", r, ms, "MISS, новий опис", cache_of(r) == "MISS" and fresh)
    r, ms = get(path)
    fresh = r.body["description"] == new_description
    line("4", f"GET /titles/{TITLE_ID}", r, ms, "знову HIT, теж новий опис", cache_of(r) == "HIT" and fresh)
    request("PATCH", path, {"description": original})

    # Оцінка користувача змінює avg_rating на сторінці тайтлу.
    login = request("POST", f"{LB_URL}{API}/auth/login", {"username": "maria", "password": "watchtrack"})
    if login.status != 200:
        print(f"{YELLOW}  Не вдалося увійти як maria ({login.status}) — крок з оцінкою пропущено{RESET}")
        return
    token = login.body["access_token"]
    rated = LB_URL + f"{API}/titles/{RATED_TITLE_ID}"
    my_title = f"{LB_URL}{API}/me/titles/{RATED_TITLE_ID}"
    request("PUT", my_title, {"status": "completed", "rating": 1}, token)  # відома стартова точка
    get(rated)
    before, ms = get(rated)
    avg_before = before.body["avg_rating"]
    line(
        "5",
        f"GET /titles/{RATED_TITLE_ID}",
        before,
        ms,
        f"avg_rating = {avg_before}",
        cache_of(before) == "HIT",
    )
    r = request("PUT", my_title, {"status": "completed", "rating": 10}, token)
    mutation(
        "6",
        f"PUT /me/titles/{RATED_TITLE_ID} (maria: 1 → 10)",
        r,
        "оцінка змінює avg_rating → DEL ключа тайтлу",
    )
    r, ms = get(rated)
    ok = cache_of(r) == "MISS" and r.body["avg_rating"] != avg_before
    line(
        "7",
        f"GET /titles/{RATED_TITLE_ID}",
        r,
        ms,
        f"MISS, avg_rating {avg_before} → {r.body['avg_rating']}",
        ok,
    )

    # Тимчасовий серіал: нова серія → MISS сезону; DELETE → кеш не віддає «привида», а 404.
    created = request(
        "POST",
        f"{LB_URL}{API}/titles",
        {
            "type": "series",
            "name": f"ЛР4 demo {time.strftime('%H%M%S')}",
            "year": 2026,
            "genres": ["drama"],
            "seasons": [{"number": 1, "episodes": [{"number": 1}, {"number": 2}]}],
        },
    )
    mutation("8", "POST /titles (тимчасовий серіал)", created, "новий тайтл → нова версія списків каталогу")
    demo_id = created.body["id"]
    title_path = f"{LB_URL}{API}/titles/{demo_id}"
    season_path = f"{title_path}/seasons/1"
    get(season_path)
    r, ms = get(season_path)
    line("9", f"GET /titles/{demo_id}/seasons/1", r, ms, "2 серії, у кеші", cache_of(r) == "HIT")
    get(title_path)
    r = request("POST", f"{season_path}/episodes", {"number": 3, "name": "Нова серія"})
    mutation(
        "10", f"POST /titles/{demo_id}/seasons/1/episodes", r, "вийшла серія 3 → DEL ключів сезону і тайтлу"
    )
    r, ms = get(season_path)
    ok = cache_of(r) == "MISS" and len(r.body["episodes"]) == 3
    line("11", f"GET /titles/{demo_id}/seasons/1", r, ms, f"MISS, серій 2 → {len(r.body['episodes'])}", ok)
    get(title_path)
    r = request("DELETE", title_path)
    mutation("12", f"DELETE /titles/{demo_id}", r, "DEL ключів тайтлу і всіх його сезонів")
    r, ms = get(title_path)
    line("13", f"GET /titles/{demo_id}", r, ms, "404, а не «привид» з кешу", r.status == 404)
    r, ms = get(season_path)
    line("14", f"GET /titles/{demo_id}/seasons/1", r, ms, "404 і для сезону", r.status == 404)


def demo_bench(seconds: float) -> None:
    header(
        f"4. Навантаження: GET /titles/{TITLE_ID} з кешем vs в обхід кешу (X-Cache-Bypass), {seconds:.0f} с"
    )
    rows = []
    for name, headers in (("Без кешу (BYPASS → БД)", ["X-Cache-Bypass: 1"]), ("З кешем (HIT → Redis)", [])):
        result = loadtest.run(
            url=LB_URL,
            paths=[f"{API}/titles/{TITLE_ID}"],
            duration=seconds,
            concurrency=32,
            procs=2,
            headers=headers,
        )
        s = result.summary()
        rows.append((name, s))
        print(
            f"  {name:<24} RPS {s['rps']:>8}  p50 {s['p50']:>6} мс  p95 {s['p95']:>6} мс  5xx {s['errors_5xx']}  X-Cache {s['cache']}"
        )
    print("\n| Режим | RPS | p50, мс | p95, мс | p99, мс | 5xx |")
    print("|---|---|---|---|---|---|")
    for name, s in rows:
        print(f"| {name} | {s['rps']} | {s['p50']} | {s['p95']} | {s['p99']} | {s['errors_5xx']} |")
    if rows[0][1]["rps"]:
        print(f"\nПропускна здатність з кешем: ×{rows[1][1]['rps'] / rows[0][1]['rps']:.1f}")


def demo_fallback() -> None:
    header("5. Fallback: кеш недоступний → сервіси читають напряму з БД (Graceful Degradation)")
    print(f"{DIM}Спершу зупини кеш в іншому терміналі:  docker stop wt-cache{RESET}\n")
    health = request("GET", f"{LB_URL}/health")
    print(f"  /health → {health.status} {health.body}\n")
    for n, path in enumerate(
        (
            f"{API}/titles/{TITLE_ID}",
            f"{API}/titles/{TITLE_ID}",
            f"{API}/titles?type=series",
            f"{API}/titles/{TITLE_ID}/seasons/1",
            f"{API}/trending",
        ),
        1,
    ):
        r, ms = get(LB_URL + path)
        line(str(n), f"GET {path}", r, ms, "200 з БД", r.status == 200 and cache_of(r) == "BYPASS")
    login = request("POST", f"{LB_URL}{API}/auth/login", {"username": "alex", "password": "watchtrack"})
    print(f"  6. POST /auth/login → {login.status}  {DIM}(сесії живуть в іншому Redis — wt-redis){RESET}")
    results.append(login.status == 200)
    print(
        f"\n{DIM}Поверни кеш: docker start wt-cache — через ≤5 с (circuit breaker) знову MISS → HIT.{RESET}"
    )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", choices=["hitmiss", "latency", "invalidation", "bench", "fallback"])
    p.add_argument("-n", type=int, default=20, help="запитів на вимір у latency")
    p.add_argument("--seconds", type=float, default=10, help="тривалість кожного прогону bench")
    a = p.parse_args()

    print(f"{BOLD}ЛР4 — розподілений кеш (Cache-Aside, Redis){RESET}   LB: {LB_URL}")
    try:
        if a.only in (None, "hitmiss"):
            demo_hitmiss()
        if a.only in (None, "latency"):
            demo_latency(a.n)
        if a.only in (None, "invalidation"):
            demo_invalidation()
        if a.only in (None, "bench"):
            demo_bench(a.seconds)
        if a.only == "fallback":
            demo_fallback()
    except NetworkError as exc:
        print(f"{RED}Сервіс недоступний: {exc}. Чи запущено `docker compose up -d`?{RESET}")
        return 1

    if not results:
        return 0
    passed = sum(results)
    color = GREEN if passed == len(results) else RED
    print(f"\n{color}Перевірок пройдено: {passed}/{len(results)}{RESET}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

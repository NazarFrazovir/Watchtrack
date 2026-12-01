"""ЛР6: демонстрація реплікації та Read/Write Separation — усі пункти захисту.

    docker compose run --rm tester scripts.replication_demo                    # topology + replication + stale + routing
    docker compose run --rm tester scripts.replication_demo --only topology    # 1. Primary/Replica, WAL, LSN
    docker compose run --rm tester scripts.replication_demo --only replication # 2. запис на primary → видно на репліці
    docker compose run --rm tester scripts.replication_demo --only stale       # 3. Replication Lag, Stale Read vs Read-Your-Writes
    docker compose run --rm tester scripts.replication_demo --only routing     # 4. який ендпоінт куди йде
    docker compose run --rm tester scripts.replication_demo --only replica-down   # 5а. після docker stop wt-db-replica
    docker compose run --rm tester scripts.replication_demo --only primary-down   # 5б. після docker stop wt-db

HTTP-запити йдуть через балансувальник (LB_URL); стан вузлів БД скрипт читає напряму з primary
(DATABASE_URL) і репліки (REPLICA_DATABASE_URL) у внутрішній мережі.
"""

import argparse
import asyncio
import os
import sys
import time

from scripts.httpclient import BOLD, DIM, GREEN, LB_URL, RED, RESET, YELLOW, NetworkError, Reply, request

API = f"{LB_URL}/api/v1"
PRIMARY_DSN = os.getenv("DATABASE_URL", "postgresql://watchtrack:watchtrack@localhost:5433/watchtrack")
REPLICA_DSN = os.getenv(
    "REPLICA_DATABASE_URL", "postgresql://watchtrack:watchtrack@localhost:5434/watchtrack"
)
results: list[bool] = []


# ------------------------------------ Допоміжне --------------------------------------


def header(title: str) -> None:
    print(f"\n{BOLD}{'=' * 100}\n{title}\n{'=' * 100}{RESET}")


def route(r: Reply) -> str:
    node = r.headers.get("x-db-node", "—")
    color = GREEN if node == "replica" else YELLOW if node == "primary" else ""
    return f"{color}{node:<8}{RESET} {DIM}{r.headers.get('x-db-route', '')}{RESET}"


def line(n: str, what: str, r: Reply, note: str, ok: bool) -> None:
    mark = f"{GREEN}✔{RESET}" if ok else f"{RED}✘{RESET}"
    print(f"{n:>3}. {what:<40} {r.status}  БД: {route(r):<52} {mark} {note}")
    results.append(ok)


async def sql(dsn: str, query: str, *args):
    import asyncpg

    conn = await asyncpg.connect(dsn.replace("postgresql+asyncpg://", "postgresql://"), timeout=3)
    try:
        return await conn.fetch(query, *args)
    finally:
        await conn.close()


def db(dsn: str, query: str, *args):
    return asyncio.run(sql(dsn, query, *args))


def login(username: str = "maria") -> tuple[str, int]:
    r = request("POST", f"{API}/auth/login", {"username": username, "password": "watchtrack"})
    if r.status != 200:
        raise SystemExit(f"Не вдалося увійти як {username}: {r.status} {r.body}")
    return r.body["access_token"], r.body["user"]["id"]


def rating_of(reply: Reply, title_id: int) -> int | None:
    for item in reply.body.get("items", []):
        if item["title"]["id"] == title_id:
            return item["rating"]
    return None


# ------------------------------------- Сценарії --------------------------------------


def demo_topology() -> None:
    header("1. Топологія: Primary (read-write) → потокова реплікація WAL → Replica (hot standby, read-only)")
    p = db(
        PRIMARY_DSN,
        "SELECT pg_is_in_recovery() AS rec, pg_current_wal_lsn()::text AS lsn, current_setting('wal_level') AS wal",
    )[0]
    print(f"  PRIMARY  wt-db          in_recovery={p['rec']}  wal_level={p['wal']}  поточний LSN={p['lsn']}")
    rows = db(
        PRIMARY_DSN,
        """SELECT application_name, client_addr::text AS addr, state, sync_state,
                  sent_lsn::text AS sent, replay_lsn::text AS replay,
                  pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)::bigint AS lag_bytes,
                  COALESCE(EXTRACT(EPOCH FROM replay_lag) * 1000, 0)::numeric(10,1) AS lag_ms
           FROM pg_stat_replication""",
    )
    for s in rows:
        print(
            f"           ↳ pg_stat_replication: {s['application_name']} ({s['addr']})  state={s['state']}  "
            f"sync_state={s['sync_state']}  sent={s['sent']}  replay={s['replay']}  відставання={s['lag_bytes']} Б / {s['lag_ms']} мс"
        )
    results.append(bool(rows) and rows[0]["state"] == "streaming")
    r = db(
        REPLICA_DSN,
        "SELECT pg_is_in_recovery() AS rec, pg_last_wal_replay_lsn()::text AS lsn, current_setting('transaction_read_only') AS ro",
    )[0]
    print(
        f"  REPLICA  wt-db-replica  in_recovery={r['rec']}  transaction_read_only={r['ro']}  відтворено до LSN={r['lsn']}"
    )
    results.append(r["rec"] is True)
    print(
        f"\n  {DIM}in_recovery=true — вузол постійно «відновлюється», застосовуючи WAL, що надсилає primary.{RESET}"
    )


def demo_replication() -> None:
    header("2. Реплікація: запис через API (на primary) з'являється на репліці")
    name = f"ЛР6 replication {time.strftime('%H:%M:%S')}"
    lsn_before = db(PRIMARY_DSN, "SELECT pg_current_wal_lsn()::text AS l")[0]["l"]
    r = request("POST", f"{API}/titles", {"type": "movie", "name": name, "year": 2026, "genres": ["drama"]})
    line(
        "1",
        "POST /titles (новий фільм)",
        r,
        f"id={r.body.get('id')}, LSN primary {lsn_before} → після запису",
        r.status == 201,
    )
    title_id = r.body["id"]
    started = time.perf_counter()
    found = None
    while time.perf_counter() - started < 10:
        rows = db(REPLICA_DSN, "SELECT name FROM titles WHERE id = $1", title_id)
        if rows:
            found = rows[0]["name"]
            break
        time.sleep(0.02)
    ms = (time.perf_counter() - started) * 1000
    ok = found == name
    print(
        f"  2. SELECT на РЕПЛІЦІ (напряму, wt-db-replica): {'знайдено' if ok else 'НЕ знайдено'} «{found}» через {ms:.0f} мс  {GREEN + '✔' + RESET if ok else RED + '✘' + RESET}"
    )
    results.append(ok)
    try:
        db(REPLICA_DSN, "INSERT INTO titles (type, name) VALUES ('movie', 'write on replica')")
        print(f"  3. INSERT на РЕПЛІЦІ: {RED}✘ виконався — репліка не read-only!{RESET}")
        results.append(False)
    except Exception as exc:  # noqa: BLE001 — саме помилку і демонструємо
        print(f"  3. INSERT на РЕПЛІЦІ напряму → {GREEN}✔ відхилено{RESET}: {DIM}{exc}{RESET}")
        results.append("read-only" in str(exc))
    request("DELETE", f"{API}/titles/{title_id}")


def demo_stale(delay_ms: int) -> None:
    header(f"3. Replication Lag {delay_ms} мс → Stale Read на репліці vs Read-Your-Writes для автора запису")
    r = request("PUT", f"{API}/lab/replication/delay?ms={delay_ms}")
    print(f"  Репліка застосовує WAL із затримкою {delay_ms} мс (recovery_min_apply_delay): {r.body}")
    time.sleep(0.5)
    token, user_id = login("maria")
    title_id = 2  # «Чорнобиль»
    before = rating_of(request("GET", f"{API}/users/{user_id}/titles?limit=100"), title_id)
    new = 10 if before != 10 else 1
    try:
        r = request("PUT", f"{API}/me/titles/{title_id}", {"status": "completed", "rating": new}, token)
        line(
            "1",
            f"PUT /me/titles/{title_id} rating {before} → {new}",
            r,
            "запис на primary + маркер LSN у Redis",
            r.status in (200, 201),
        )

        r = request("GET", f"{API}/users/{user_id}/titles?limit=100")
        seen = rating_of(r, title_id)
        line(
            "2",
            f"GET /users/{user_id}/titles (публічний, eventual)",
            r,
            f"STALE READ: репліка ще показує {seen}, а не {new}"
            if seen != new
            else "уже свіже (затримка замала?)",
            seen != new and r.headers.get("x-db-node") == "replica",
        )
        r = request("GET", f"{API}/me/titles?limit=100", token=token)
        seen = rating_of(r, title_id)
        line(
            "3",
            "GET /me/titles (автор запису, RYW)",
            r,
            f"свіжі дані: {seen} — репліка відстає, тож читання пішло на primary",
            seen == new and r.headers.get("x-db-node") == "primary",
        )
        lag = request("GET", f"{API}/lab/replication").body
        standby = (lag.get("primary", {}).get("standbys") or [{}])[0]
        print(
            f"  {DIM}pg_stat_replication: replay_lag={standby.get('replay_lag_ms')} мс, відставання {standby.get('lag_bytes')} Б{RESET}"
        )

        time.sleep(delay_ms / 1000 + 0.6)
        r = request("GET", f"{API}/users/{user_id}/titles?limit=100")
        seen = rating_of(r, title_id)
        line(
            "4",
            f"через {delay_ms / 1000 + 0.6:.1f} с: GET /users/{user_id}/titles",
            r,
            f"репліка наздогнала: {seen}",
            seen == new,
        )
        r = request("GET", f"{API}/me/titles?limit=100", token=token)
        line(
            "5",
            "через той самий час: GET /me/titles",
            r,
            "LSN звірено — знову читаємо з репліки",
            r.headers.get("x-db-node") == "replica",
        )
    finally:
        request("PUT", f"{API}/lab/replication/delay?ms=0")
        print(f"  {DIM}Затримку вимкнено (recovery_min_apply_delay = 0).{RESET}")


def demo_routing() -> None:
    header("4. Read/Write Separation: куди маршрутизується кожен тип операції")
    token, user_id = login("alex")
    cases = [
        ("GET", "/titles/1", None, "каталог через кеш: MISS заповнюється з primary"),
        ("GET", "/titles?type=series", None, "те саме для списку каталогу"),
        ("GET", "/trending?days=2", None, "аналітика: eventual → репліка"),
        ("GET", f"/users/{user_id}", None, "публічний профіль: eventual → репліка"),
        ("GET", f"/users/{user_id}/stats", None, "аналітичний звіт: eventual → репліка"),
        ("GET", "/me/titles", token, "свій список: read-your-writes"),
        ("GET", "/auth/me", token, "автентифікація: strong → primary"),
        ("PUT", "/me/titles/7", token, "запис → лише primary"),
        ("GET", "/me/titles", token, "одразу після запису: RYW звіряє LSN"),
    ]
    request("DELETE", f"{API}/lab/cache")
    print(f"  {'Запит':<34} {'вузол':<9} {'причина':<40} пояснення")
    for method, path, tok, note in cases:
        body = {"status": "watching", "rating": 8} if method == "PUT" else None
        r = request(method, f"{API}{path}", body, tok)
        print(f"  {method + ' ' + path:<34} {route(r):<60} {DIM}{note}{RESET}")
        results.append(r.status < 500)


def demo_replica_down() -> None:
    header("5а. Відмова REPLICA: читання автоматично переходять на primary (Primary Fallback)")
    print(f"  {DIM}Спершу: docker stop wt-db-replica{RESET}\n")
    h = request("GET", f"{LB_URL}/health")
    print(f"  /health → {h.status} {h.body}")
    token, user_id = login("alex")
    for n, (path, tok) in enumerate(
        (
            (f"/users/{user_id}", None),
            ("/trending?days=5", None),
            ("/me/titles", token),
            (f"/users/{user_id}/stats", None),
        ),
        1,
    ):
        r = request("GET", f"{API}{path}", token=tok)
        line(
            str(n),
            f"GET {path}",
            r,
            "200 з primary",
            r.status == 200 and r.headers.get("x-db-node") == "primary",
        )
    r = request("PUT", f"{API}/me/titles/6", {"status": "watching", "rating": 7}, token)
    line("5", "PUT /me/titles/6", r, "запис працює як завжди", r.status in (200, 201))
    print(
        f"\n  {DIM}Поверни: docker start wt-db-replica — репліка дожене primary через слот реплікації.{RESET}"
    )


def demo_primary_down() -> None:
    header("5б. Відмова PRIMARY: Read-Only Mode — записи 503, некритичні читання з репліки")
    print(f"  {DIM}Спершу: docker stop wt-db{RESET}\n")
    h = request("GET", f"{LB_URL}/health")
    print(f"  /health → {h.status} {h.body}")
    r = request("PUT", f"{API}/users/1/titles/6", {"status": "watching", "rating": 7})
    line(
        "1",
        "PUT /users/1/titles/6 (запис)",
        r,
        "503 read_only_mode",
        r.status == 503 and r.body["error"]["code"] == "read_only_mode",
    )
    r = request("POST", f"{API}/titles", {"type": "movie", "name": "during outage"})
    line(
        "2",
        "POST /titles (запис)",
        r,
        "503 read_only_mode",
        r.status == 503 and r.body["error"]["code"] == "read_only_mode",
    )
    for n, path in enumerate(("/users/1", "/users/1/titles", "/trending?days=7", "/titles/1"), 3):
        r = request("GET", f"{API}{path}")
        line(str(n), f"GET {path}", r, "читання працює (репліка або кеш)", r.status == 200)
    r = request("POST", f"{API}/auth/login", {"username": "alex", "password": "watchtrack"})
    line("7", "POST /auth/login (strong)", r, "503: автентифікація лише з primary", r.status == 503)
    print(
        f"\n  {DIM}Поверни: docker start wt-db — записи відновляться, коли health-check побачить primary (~1–5 с).{RESET}"
    )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument(
        "--only", choices=["topology", "replication", "stale", "routing", "replica-down", "primary-down"]
    )
    p.add_argument("--delay", type=int, default=3000, help="штучна затримка реплікації для stale, мс")
    a = p.parse_args()
    print(f"{BOLD}ЛР6 — реплікація PostgreSQL і Read/Write Separation{RESET}   LB: {LB_URL}")
    try:
        if a.only in (None, "topology"):
            demo_topology()
        if a.only in (None, "replication"):
            demo_replication()
        if a.only in (None, "stale"):
            demo_stale(a.delay)
        if a.only in (None, "routing"):
            demo_routing()
        if a.only == "replica-down":
            demo_replica_down()
        if a.only == "primary-down":
            demo_primary_down()
    except NetworkError as exc:
        print(f"{RED}Сервіс недоступний: {exc}{RESET}")
        return 1
    if not results:
        return 0
    passed = sum(results)
    color = GREEN if passed == len(results) else RED
    print(f"\n{color}Перевірок пройдено: {passed}/{len(results)}{RESET}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

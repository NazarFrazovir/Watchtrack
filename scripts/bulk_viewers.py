"""ЛР4: реалістичний обсяг даних для вимірювання Cold vs Hot.

На демо-даних (3 користувачі) сторінка тайтлу рахується за кілька мілісекунд, і кеш
виглядає «непотрібним». У «ніч прем'єри» (BN-3) у популярного серіалу сотні тисяч записів
у списках користувачів, і агрегати AVG(rating) / COUNT(...) на кожен перегляд сторінки
стають дорогими. Скрипт додає N синтетичних глядачів одному тайтлу:

  * N користувачів bulk_000001… (без пароля — увійти ними не можна);
  * для кожного запис у user_titles: статус watching/completed, оцінка 1–10,
    updated_at — випадковий момент за останні 7 днів (впливає і на тренди).

Повторний запуск нічого не дублює (ON CONFLICT DO NOTHING). Наприкінці кеш очищається
через API, щоб наступний запит гарантовано порахувався з нових даних.

    docker compose run --rm tester scripts.bulk_viewers                 # 200 000 глядачів тайтлу 1
    docker compose run --rm tester scripts.bulk_viewers --viewers 50000 --title 2
    docker compose run --rm tester scripts.bulk_viewers --remove        # прибрати синтетичних глядачів
"""

import argparse
import asyncio
import os
import sys
import time

from scripts.httpclient import BOLD, GREEN, LB_URL, RESET, NetworkError, request

INSERT_USERS = """
INSERT INTO users (username, email, display_name)
SELECT format('bulk_%s', lpad(n::text, 6, '0')), format('bulk_%s@bulk.example', n), 'Bulk viewer'
FROM generate_series(1, $1) AS n
ON CONFLICT DO NOTHING
"""

INSERT_VIEWS = """
INSERT INTO user_titles (user_id, title_id, status, rating, updated_at)
SELECT u.id,
       $1,
       (CASE WHEN random() < 0.7 THEN 'watching' ELSE 'completed' END)::watch_status,
       1 + floor(random() * 10)::int,
       now() - random() * interval '7 days'
FROM users u
WHERE u.username LIKE 'bulk\\_%'
ON CONFLICT DO NOTHING
"""


def dsn() -> str:
    url = os.getenv("DATABASE_URL", "postgresql://watchtrack:watchtrack@localhost:5433/watchtrack")
    return url.replace("postgresql+asyncpg://", "postgresql://")


async def fill(viewers: int, title_id: int) -> None:
    import asyncpg

    conn = await asyncpg.connect(dsn())
    try:
        started = time.perf_counter()
        await conn.execute(INSERT_USERS, viewers)
        status = await conn.execute(INSERT_VIEWS, title_id)
        await conn.execute("ANALYZE users; ANALYZE user_titles;")
        total = await conn.fetchval("SELECT count(*) FROM user_titles WHERE title_id = $1", title_id)
        print(
            f"Додано записів у user_titles: {status.split()[-1]}  "
            f"(усього в тайтлу {title_id}: {total:,})  за {time.perf_counter() - started:.1f} с"
        )
    finally:
        await conn.close()


async def remove() -> None:
    import asyncpg

    conn = await asyncpg.connect(dsn())
    try:
        status = await conn.execute("DELETE FROM users WHERE username LIKE 'bulk\\_%'")
        print(f"Видалено синтетичних користувачів: {status.split()[-1]} (їхні записи — каскадно)")
    finally:
        await conn.close()


def flush_cache() -> None:
    try:
        r = request("DELETE", f"{LB_URL}/api/v1/lab/cache")
        print(f"Кеш очищено: {r.body}")
    except NetworkError as exc:
        print(f"Не вдалося очистити кеш через API ({exc}). Дані оновляться за TTL.")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--viewers", type=int, default=200_000)
    p.add_argument("--title", type=int, default=1, help="id тайтлу (1 — «Пуститися берега»)")
    p.add_argument("--remove", action="store_true", help="видалити всіх синтетичних глядачів")
    a = p.parse_args()

    print(f"{BOLD}ЛР4: масове наповнення для вимірювань кешу{RESET}")
    asyncio.run(remove() if a.remove else fill(a.viewers, a.title))
    flush_cache()
    print(f"{GREEN}Готово.{RESET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

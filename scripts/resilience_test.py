"""ЛР2, сценарій Restart / Instance Loss.

Бізнес-сценарій «марафон серіалу»: користувач по черзі відмічає всі 62 серії
«Пуститися берега» через балансувальник. Поки скрипт працює, в іншому терміналі
аварійно зупини один інстанс:

    docker kill wt-api-1

Очікуваний результат:
  * балансувальник перемикає трафік на api-2 (видно в колонці «інстанс»);
  * сесія не губиться (вона в Redis, а не в пам'яті вбитого процесу);
  * запит, що «завис» на вбитому вузлі, безпечно повторюється клієнтом — відмітка ідемпотентна;
  * у кінці: рівно 62 відмітки, статус completed, жодних дублікатів чи втрат.

Потім поверни інстанс: docker start wt-api-1

Запуск (однаково на Mac і Windows):
    docker compose run --rm tester scripts.resilience_test
"""

import argparse
import sys
import time
from collections import Counter

from scripts.httpclient import BOLD, DIM, GREEN, LB_URL, RED, RESET, YELLOW, NetworkError, Reply, request

API = LB_URL + "/api/v1"
TITLE_ID = 1  # «Пуститися берега»: 5 сезонів, 62 серії
RETRYABLE = {502, 503, 504}


def call_with_retry(method: str, url: str, token: str | None = None, attempts: int = 6) -> tuple[Reply, int]:
    """Клієнтський retry з експоненційною паузою. Безпечний, бо операція ідемпотентна."""
    delay = 0.3
    for attempt in range(1, attempts + 1):
        try:
            reply = request(method, url, token=token, timeout=5)
            if reply.status not in RETRYABLE:
                return reply, attempt - 1
            reason = f"HTTP {reply.status}"
        except NetworkError as err:
            reason = f"мережа: {err}"
        print(f"      {YELLOW}↻ спроба {attempt} не вдалася ({reason}), повтор через {delay:.1f} с{RESET}")
        time.sleep(delay)
        delay = min(delay * 2, 3)
    raise SystemExit(f"{RED}Сервіс недоступний після {attempts} спроб — обидва інстанси впали?{RESET}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--delay", type=float, default=0.5, help="пауза між відмітками, с (за замовч. 0.5)")
    args = parser.parse_args()

    suffix = str(int(time.time()))[-6:]
    username, password = f"marathon_{suffix}", "resilience-123"

    print(f"{BOLD}Instance Loss: 62 відмітки серій через балансувальник {LB_URL}{RESET}")
    print(f"{YELLOW}{BOLD}>>> Під час виконання в ІНШОМУ терміналі виконай:  docker kill wt-api-1{RESET}\n")

    reply, _ = call_with_retry("GET", f"{LB_URL}/health")
    reply = request(
        "POST", f"{API}/users", {"username": username, "email": f"{username}@ex.com", "password": password}
    )
    if reply.status != 201:
        print(f"{RED}Не вдалося створити користувача: {reply.status} {reply.body}{RESET}")
        return 1
    reply = request("POST", f"{API}/auth/login", {"username": username, "password": password})
    token = reply.body["access_token"]
    print(f"{DIM}Користувач {username}, сесію видав {reply.body['issued_by']}{RESET}")

    title, _ = call_with_retry("GET", f"{API}/titles/{TITLE_ID}")
    episode_ids: list[int] = []
    for season in title.body["seasons"]:
        season_reply, _ = call_with_retry("GET", f"{API}/titles/{TITLE_ID}/seasons/{season['number']}")
        episode_ids += [e["id"] for e in season_reply.body["episodes"]]
    print(f"{DIM}Серіал «{title.body['name']}»: {len(episode_ids)} серій{RESET}\n")
    print(f"{'#':>4}  {'серія':>6}  {'інстанс':<8} {'HTTP':<5} прогрес")

    served_by: Counter[str] = Counter()
    total_retries = 0
    for i, episode_id in enumerate(episode_ids, start=1):
        reply, retries = call_with_retry("POST", f"{API}/me/episodes/{episode_id}/watch", token)
        total_retries += retries
        if reply.status not in (200, 201):
            print(f"{RED}Неочікувана відповідь: {reply.status} {reply.body}{RESET}")
            return 1
        served_by[reply.instance] += 1
        p = reply.body["progress"]
        color = GREEN if reply.instance == "api-2" else ""
        note = "" if reply.status == 201 else f" {DIM}(вже було відмічено — повтор після збою){RESET}"
        print(
            f"{i:>4}  {episode_id:>6}  {color}{reply.instance:<8}{RESET} {reply.status:<5} "
            f"{p['watched_episodes']}/{p['total_episodes']} {p['status']}{note}"
        )
        time.sleep(args.delay)

    # Фінальна перевірка — читаємо стан ще раз, з будь-якого живого інстансу.
    progress, _ = call_with_retry("GET", f"{API}/me/titles/{TITLE_ID}/progress", token)
    p = progress.body
    checks = {
        f"усі серії відмічено: {p['watched_episodes']}/{p['total_episodes']}": (
            p["watched_episodes"] == p["total_episodes"] == len(episode_ids)
        ),
        f"статус completed (зараз: {p['status']})": p["status"] == "completed",
        "сесія пережила падіння інстансу (останній запит з тим самим токеном)": progress.status == 200,
    }

    print(f"\n{BOLD}Розподіл запитів:{RESET} " + ", ".join(f"{k}: {v}" for k, v in sorted(served_by.items())))
    print(f"{BOLD}Повторів після збоїв:{RESET} {total_retries}")
    for text, ok in checks.items():
        print(f"  {GREEN + '✔' if ok else RED + '✘'}{RESET} {text}")

    if len(served_by) < 2:
        print(
            f"\n{YELLOW}Підказка: усі запити обробив один інстанс. Якщо ти вбив api-1 — це очікувано "
            f"для запитів після збою. Перевір, що на початку працювали обидва.{RESET}"
        )
    passed = all(checks.values())
    print(
        f"\n{(GREEN if passed else RED) + BOLD}{'Дані не втрачено' if passed else 'ПЕРЕВІРКУ НЕ ПРОЙДЕНО'}{RESET}"
    )
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

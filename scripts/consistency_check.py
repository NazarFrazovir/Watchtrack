"""ЛР2, сценарій Cross-Instance Consistency.

Ланцюжок запитів навмисно розкидано по РІЗНИХ інстансах (без балансувальника і без sticky sessions):
кожен крок звертається напряму до api-1 або api-2 і перевіряє, що бачить актуальний стан,
записаний іншим вузлом.

Запуск (однаково на Mac і Windows):
    docker compose run --rm tester scripts.consistency_check
Локально (якщо API запущені на 8001/8002):
    python -m scripts.consistency_check
"""

import sys
import time

from scripts.httpclient import (
    API1_URL,
    API2_URL,
    BOLD,
    DIM,
    GREEN,
    RED,
    RESET,
    NetworkError,
    Reply,
    request,
)

NODES = {"api-1": API1_URL, "api-2": API2_URL}
results: list[bool] = []


def step(n: int, node: str, method: str, path: str, check: str, ok: bool, reply: Reply) -> None:
    mark = f"{GREEN}✔{RESET}" if ok else f"{RED}✘{RESET}"
    served = reply.instance
    route_ok = served == node
    route = f"{served}" if route_ok else f"{RED}{served} (очікувався {node}){RESET}"
    print(f"{n:>2}. {method:<6} {path:<42} → {route:<6} {reply.status}  {mark} {check}")
    results.append(ok and route_ok)


def call(node: str, method: str, path: str, body: object = None, token: str | None = None) -> Reply:
    return request(method, NODES[node] + "/api/v1" + path, body, token)


def first_episode_id(title_id: int) -> int:
    season = call("api-1", "GET", f"/titles/{title_id}/seasons/1").body
    return season["episodes"][0]["id"]


def main() -> int:
    suffix = str(int(time.time()))[-6:]
    username, password = f"cc_{suffix}", "consistency-123"
    movie_id, series_id = 6, 2  # «Початок» і «Чорнобиль» з демо-даних

    print(f"{BOLD}Cross-Instance Consistency: запити чергуються між api-1 і api-2{RESET}")
    print(f"{DIM}api-1 = {API1_URL}   api-2 = {API2_URL}   користувач: {username}{RESET}\n")

    try:
        # 1. POST → api-1: реєстрація
        r = call(
            "api-1",
            "POST",
            "/users",
            {"username": username, "email": f"{username}@ex.com", "password": password},
        )
        step(1, "api-1", "POST", "/users", "користувача створено", r.status == 201, r)
        user_id = r.body["id"]

        # 2. POST → api-2: вхід (сесія записується в Redis вузлом api-2)
        r = call("api-2", "POST", "/auth/login", {"username": username, "password": password})
        step(2, "api-2", "POST", "/auth/login", f"сесію видав {r.body.get('issued_by')}", r.status == 200, r)
        token = r.body["access_token"]

        # 3. GET → api-1: сесію, створену api-2, бачить api-1
        r = call("api-1", "GET", "/auth/me", token=token)
        ok = (
            r.status == 200 and r.body["user"]["id"] == user_id and r.body["session"]["created_by"] == "api-2"
        )
        step(3, "api-1", "GET", "/auth/me", "api-1 приймає сесію від api-2", ok, r)

        # 4. PUT → api-2: оцінка фільму
        r = call("api-2", "PUT", f"/me/titles/{movie_id}", {"status": "completed", "rating": 9}, token)
        step(4, "api-2", "PUT", f"/me/titles/{movie_id}", "оцінка 9 збережена", r.status in (200, 201), r)

        # 5. GET → api-1: бачить оцінку, записану api-2
        r = call("api-1", "GET", "/me/titles", token=token)
        rating = next((i["rating"] for i in r.body["items"] if i["title"]["id"] == movie_id), None)
        step(5, "api-1", "GET", "/me/titles", f"api-1 бачить rating={rating}", rating == 9, r)

        # 6. PUT → api-2: оновлення оцінки
        r = call("api-2", "PUT", f"/me/titles/{movie_id}", {"status": "completed", "rating": 7}, token)
        step(6, "api-2", "PUT", f"/me/titles/{movie_id}", "оцінку змінено на 7", r.status == 200, r)

        # 7. GET → api-1: бачить оновлене значення (немає застарілої копії в пам'яті)
        r = call("api-1", "GET", "/me/titles", token=token)
        rating = next((i["rating"] for i in r.body["items"] if i["title"]["id"] == movie_id), None)
        step(7, "api-1", "GET", "/me/titles", f"api-1 бачить rating={rating}", rating == 7, r)

        # 8. POST → api-1: відмітка серії
        episode_id = first_episode_id(series_id)
        r = call("api-1", "POST", f"/me/episodes/{episode_id}/watch", token=token)
        step(8, "api-1", "POST", f"/me/episodes/{episode_id}/watch", "серію відмічено", r.status == 201, r)

        # 9. GET → api-2: прогрес, порахований іншим вузлом
        r = call("api-2", "GET", f"/me/titles/{series_id}/progress", token=token)
        ok = r.status == 200 and r.body["watched_episodes"] == 1 and r.body["status"] == "watching"
        step(9, "api-2", "GET", f"/me/titles/{series_id}/progress", "watched=1, status=watching", ok, r)

        # 10. POST → api-2: повтор тієї ж відмітки іншим вузлом (ідемпотентність)
        r = call("api-2", "POST", f"/me/episodes/{episode_id}/watch", token=token)
        ok = r.status == 200 and r.body["episodes_marked"] == 0
        step(10, "api-2", "POST", f"/me/episodes/{episode_id}/watch", "повтор не дублює (200)", ok, r)

        # 11–12. Спільний кеш: api-1 рахує і кладе в Redis, api-2 отримує HIT
        call("api-1", "GET", "/trending?days=30&limit=5")
        r = call("api-1", "GET", "/trending?days=30&limit=5")
        step(11, "api-1", "GET", "/trending", f"X-Cache: {r.headers.get('x-cache')}", r.status == 200, r)
        r = call("api-2", "GET", "/trending?days=30&limit=5")
        hit = r.headers.get("x-cache") == "HIT"
        step(12, "api-2", "GET", "/trending", f"X-Cache: {r.headers.get('x-cache')} (кеш спільний)", hit, r)

        # 13–15. Спільний лічильник невдалих входів: 3 спроби на api-1 + 2 на api-2 = блокування
        for node in ("api-1", "api-1", "api-1", "api-2", "api-2"):
            call(node, "POST", "/auth/login", {"username": username, "password": "wrong-password"})
        r = call("api-1", "POST", "/auth/login", {"username": username, "password": password})
        ok = r.status == 429
        step(
            13,
            "api-1",
            "POST",
            "/auth/login",
            "5 невдалих спроб на 2 вузлах → 429 навіть з вірним паролем",
            ok,
            r,
        )

        # 14. POST → api-1: вихід
        r = call("api-1", "POST", "/auth/logout", token=token)
        step(14, "api-1", "POST", "/auth/logout", "сесію видалено", r.status == 204, r)

        # 15. GET → api-2: сесія недійсна і на іншому вузлі
        r = call("api-2", "GET", "/auth/me", token=token)
        step(15, "api-2", "GET", "/auth/me", "api-2 теж не приймає токен (401)", r.status == 401, r)
    except NetworkError as err:
        print(f"\n{RED}Інстанс недоступний: {err}{RESET}")
        print("Переконайся, що обидва інстанси запущені: docker compose ps")
        return 2
    except (KeyError, TypeError) as err:
        print(f"\n{RED}Неочікувана відповідь сервера: {err!r}{RESET}")
        return 1

    passed = sum(results)
    color = GREEN if passed == len(results) else RED
    print(f"\n{color}{BOLD}Результат: {passed}/{len(results)} перевірок пройдено{RESET}")
    if passed == len(results):
        print("Будь-який інстанс бачить актуальний стан, записаний іншим. Sticky sessions не потрібні.")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

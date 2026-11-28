"""Керування балансувальником HAProxy через Runtime API (ЛР3) — без перезапуску.

    docker compose run --rm tester scripts.lbctl status                 # пул, стан вузлів, розподіл
    docker compose run --rm tester scripts.lbctl algo leastconn         # перемкнути алгоритм наживо
    docker compose run --rm tester scripts.lbctl algo default           # повернути LB_ALGORITHM з .env
    docker compose run --rm tester scripts.lbctl disable api-2          # вивести вузол з пулу (drain)
    docker compose run --rm tester scripts.lbctl enable api-2
    docker compose run --rm tester scripts.lbctl weight api-1 5         # вага у Weighted RR
    docker compose run --rm tester scripts.lbctl maxconn api-3 0        # ліміт з'єднань вузла (0 — без ліміту)
    docker compose run --rm tester scripts.lbctl reset                  # обнулити лічильники статистики

Runtime API слухає лише у внутрішній мережі (lb:9999) — з хоста його не видно.
"""

import csv
import io
import os
import socket
import sys
import urllib.request

ADMIN = os.getenv("HAPROXY_ADMIN", "localhost:9999")
LB_URL = os.getenv("LB_URL", "http://localhost:8000")
MAP_FILE = "/usr/local/etc/haproxy/algo.map"
ALGORITHMS = ("roundrobin", "leastconn", "weighted", "source")
BACKENDS = tuple(f"be_{a}" for a in ALGORITHMS)


def command(cmd: str) -> str:
    host, port = ADMIN.rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=5) as sock:
        sock.sendall(cmd.encode() + b"\n")
        chunks = []
        while data := sock.recv(65536):
            chunks.append(data)
    return b"".join(chunks).decode()


def stats() -> list[dict[str, str]]:
    raw = command("show stat").lstrip("# ")
    return list(csv.DictReader(io.StringIO(raw)))


def active_backend() -> str:
    """Який backend реально обслуговує трафік — питаємо самого балансувальника."""
    with urllib.request.urlopen(f"{LB_URL}/health", timeout=5) as resp:
        return resp.headers.get("X-LB-Backend", "?")


def set_algorithm(name: str) -> None:
    command(f"clear map {MAP_FILE}")
    if name != "default":
        if name not in ALGORITHMS:
            raise SystemExit(f"Невідомий алгоритм '{name}'. Доступні: {', '.join(ALGORITHMS)}, default")
        command(f"add map {MAP_FILE} active be_{name}")


def set_server_state(server: str, state: str) -> None:
    for backend in BACKENDS:
        command(f"set server {backend}/{server} state {state}")


def set_maxconn(server: str, value: int) -> None:
    """Ліміт одночасних запитів на вузол (0 — без ліміту). Надлишок чекає в черзі HAProxy."""
    for backend in BACKENDS:
        command(f"set maxconn server {backend}/{server} {value}")


def servers(backend: str) -> list[dict[str, str]]:
    return [r for r in stats() if r["pxname"] == backend and r["svname"] not in ("FRONTEND", "BACKEND")]


def print_status() -> None:
    backend = active_backend()
    print(f"Активний алгоритм: {backend.removeprefix('be_')}  (backend {backend})\n")
    print(f"{'вузол':<7} {'стан':<20} {'вага':>4} {'зараз':>6} {'усього':>8}  {'health-check':<22}")
    for row in servers(backend):
        check = f"{row.get('check_status', '')} {row.get('check_code', '')}".strip()
        print(
            f"{row['svname']:<7} {row['status']:<20} {row['weight']:>4} {row['scur']:>6} "
            f"{row['stot']:>8}  {check:<22}"
        )
    print(
        "\nстан: UP — у пулі; DOWN — виключено health-check'ом; MAINT — вимкнено вручну або контейнера немає"
    )


def main(argv: list[str]) -> int:
    if not argv or argv[0] in {"-h", "--help"}:
        print(__doc__)
        return 0
    cmd, *args = argv
    if cmd == "status":
        print_status()
    elif cmd == "algo" and len(args) == 1:
        set_algorithm(args[0])
        print(f"Алгоритм перемкнуто → {active_backend().removeprefix('be_')} (без перезапуску HAProxy)")
    elif cmd in {"disable", "enable"} and len(args) == 1:
        set_server_state(args[0], "maint" if cmd == "disable" else "ready")
        print(f"{args[0]}: {'виведено з пулу (MAINT)' if cmd == 'disable' else 'повернуто в пул'}")
    elif cmd == "weight" and len(args) == 2:
        print(command(f"set weight be_weighted/{args[0]} {args[1]}").strip() or f"вага {args[0]} = {args[1]}")
    elif cmd == "maxconn" and len(args) == 2:
        set_maxconn(args[0], int(args[1]))
        print(f"{args[0]}: maxconn = {args[1] if args[1] != '0' else 'без ліміту'}")
    elif cmd == "reset":
        command("clear counters all")
        print("Лічильники статистики обнулено")
    elif cmd == "raw":
        print(command(" ".join(args)))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

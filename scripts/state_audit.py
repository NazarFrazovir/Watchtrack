"""Автоматичний аудит стану (ЛР2, п. 2.1): шукає в коді застосунку конструкції,
що можуть тримати стан у пам'яті конкретного процесу.

Що вважається проблемою (CRITICAL):
  * змінювані контейнери на рівні модуля (dict/list/set) без анотації Final;
  * оператори global / nonlocal (мутація спільних змінних між запитами);
  * локальні блокування threading/asyncio.Lock, Semaphore, Condition;
  * змінювані атрибути класу (спільні для всіх екземплярів);
  * запис у локальні файли (open(..., "w"/"a")).

Що допустимо (EPHEMERAL / LOCAL SAFE) — фіксується у звіті з поясненням:
  * пули з'єднань (engine, Redis) — інфраструктура процесу без бізнес-даних;
  * lru_cache для незмінної конфігурації;
  * константи з анотацією Final.

Запуск:  python -m scripts.state_audit           (або в контейнері: docker compose run --rm tester scripts.state_audit)
Код виходу 1, якщо знайдено CRITICAL — можна вбудувати в CI.
"""

import ast
import os
import sys
from dataclasses import dataclass
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"

MUTABLE_NODES = (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)
MUTABLE_FACTORIES = {"dict", "list", "set", "defaultdict", "deque", "OrderedDict", "Counter"}
LOCK_FACTORIES = {"Lock", "RLock", "Semaphore", "BoundedSemaphore", "Condition", "Event"}
PROCESS_RESOURCES = {
    "create_async_engine": "пул з'єднань PostgreSQL",
    "async_sessionmaker": "фабрика сесій БД (без даних)",
    "from_url": "пул з'єднань Redis",
    "CacheClient": "клієнт кешу: пул з'єднань + circuit breaker (шлях запиту, не дані)",
    "NodeBreaker": "стан вузла БД для маршрутизації (шлях запиту, не дані; ЛР6)",
}
# Декларативна конфігурація фреймворків: читається лише при імпорті.
FRAMEWORK_CONFIG_ATTRS = {"__tablename__", "__table_args__", "__mapper_args__", "model_config", "metadata"}


@dataclass
class Finding:
    level: str  # CRITICAL | SAFE
    where: str
    what: str
    why: str


def _call_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.IfExp):  # engine = create_async_engine(...) if url else None
        return _call_name(node.body)
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            return func.attr
    return None


def _is_final(annotation: ast.expr | None) -> bool:
    if annotation is None:
        return False
    target = annotation.value if isinstance(annotation, ast.Subscript) else annotation
    return (isinstance(target, ast.Name) and target.id == "Final") or (
        isinstance(target, ast.Attribute) and target.attr == "Final"
    )


def _is_mutable(value: ast.expr | None) -> bool:
    return isinstance(value, MUTABLE_NODES) or _call_name(value) in MUTABLE_FACTORIES


def audit_file(path: Path) -> list[Finding]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    rel = path.relative_to(APP_DIR.parent).as_posix()
    findings: list[Finding] = []

    def loc(node: ast.AST) -> str:
        return f"{rel}:{node.lineno}"

    # 1. Рівень модуля
    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = ", ".join(t.id for t in targets if isinstance(t, ast.Name)) or "?"
            annotation = node.annotation if isinstance(node, ast.AnnAssign) else None
            call = _call_name(node.value)
            if _is_final(annotation) and (_is_mutable(node.value) or call == "MappingProxyType"):
                findings.append(Finding("SAFE", loc(node), f"{names}: Final", "константа лише для читання"))
            elif _is_mutable(node.value):
                findings.append(
                    Finding(
                        "CRITICAL",
                        loc(node),
                        f"{names} = <змінюваний контейнер>",
                        "спільна пам'ять процесу між запитами; інші інстанси її не бачать",
                    )
                )
            elif call in PROCESS_RESOURCES:
                findings.append(Finding("SAFE", loc(node), names, PROCESS_RESOURCES[call]))

    for node in ast.walk(tree):
        # 2. global / nonlocal
        if isinstance(node, ast.Global | ast.Nonlocal):
            kind = "global" if isinstance(node, ast.Global) else "nonlocal"
            findings.append(
                Finding(
                    "CRITICAL",
                    loc(node),
                    f"{kind} {', '.join(node.names)}",
                    "мутація стану процесу між запитами",
                )
            )
        # 3. Кеш у пам'яті процесу
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for deco in node.decorator_list:
                name = _call_name(deco) or (deco.id if isinstance(deco, ast.Name) else None)
                if name in {"lru_cache", "cache"}:
                    has_args = bool(node.args.args or node.args.kwonlyargs)
                    findings.append(
                        Finding(
                            "CRITICAL" if has_args else "SAFE",
                            loc(node),
                            f"@{name} {node.name}()",
                            "локальний кеш даних — розійдеться між інстансами"
                            if has_args
                            else "один незмінний об'єкт конфігурації на процес",
                        )
                    )
        # 4. Змінювані атрибути класів
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.Assign | ast.AnnAssign):
                    targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                    for t in targets:
                        if not isinstance(t, ast.Name) or not _is_mutable(item.value):
                            continue
                        if t.id in FRAMEWORK_CONFIG_ATTRS:
                            findings.append(
                                Finding(
                                    "SAFE",
                                    loc(item),
                                    f"{node.name}.{t.id}",
                                    "декларативна конфігурація ORM/Pydantic",
                                )
                            )
                        else:
                            findings.append(
                                Finding(
                                    "CRITICAL",
                                    loc(item),
                                    f"{node.name}.{t.id}",
                                    "атрибут класу спільний для всіх запитів",
                                )
                            )
        # 5. Локальні блокування та запис у файли
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name in LOCK_FACTORIES:
                findings.append(
                    Finding("CRITICAL", loc(node), f"{name}()", "блокування діє лише в одному процесі")
                )
            writes_file = (
                name == "open"
                and len(node.args) > 1
                and isinstance(node.args[1], ast.Constant)
                and any(m in str(node.args[1].value) for m in "wax")
            )
            if writes_file:
                findings.append(
                    Finding("CRITICAL", loc(node), "open(..., 'w')", "стан у локальній файловій системі")
                )
    return _dedupe(findings)


def _dedupe(findings: list[Finding]) -> list[Finding]:
    seen, unique = set(), []
    for f in findings:
        key = (f.where, f.what)
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def main() -> int:
    plain = bool(os.getenv("NO_COLOR"))
    red, green, reset = ("", "", "") if plain else ("\033[31m", "\033[32m", "\033[0m")
    findings = [f for path in sorted(APP_DIR.rglob("*.py")) for f in audit_file(path)]
    critical = [f for f in findings if f.level == "CRITICAL"]

    print(
        f"Аудит стану: {APP_DIR.relative_to(APP_DIR.parent)}/  ({len(list(APP_DIR.rglob('*.py')))} файлів)\n"
    )
    for f in sorted(findings, key=lambda x: (x.level != "CRITICAL", x.where)):
        mark = f"{red}✘ CRITICAL{reset}" if f.level == "CRITICAL" else f"{green}✔ SAFE    {reset}"
        print(f"{mark}  {f.where:<34} {f.what:<40} {f.why}")

    print(f"\nCRITICAL: {len(critical)}   SAFE (зафіксовано й обґрунтовано): {len(findings) - len(critical)}")
    print(
        f"{green}Прихованого стану в пам'яті процесу не знайдено.{reset}"
        if not critical
        else f"{red}Знайдено stateful-конструкції — їх треба винести у PostgreSQL/Redis.{reset}"
    )
    return 1 if critical else 0


if __name__ == "__main__":
    sys.exit(main())

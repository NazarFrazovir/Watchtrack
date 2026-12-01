"""ЛР5: звіт з результатів k6 → таблиці, SVG-графіки і картка System Performance Baseline.

    docker compose run --rm report            # у Docker (Python на ПК не потрібен)
    python load-tests/report.py               # або локально, з кореня репозиторію

Читає load-tests/results/<сценарій>-<мітка>.json (їх пише handleSummary k6-скриптів) і створює:
  * load-tests/REPORT.md         — повний звіт: середовище, таблиці, аналіз, картка Baseline;
  * docs/lr5-*.svg               — графіки Throughput, Latency p50/p95/p99, Error Rate, 1 vs N, кеш;
  * README.md                    — те саме між маркерами <!-- LR5-RESULTS:START/END --> (розділ 10).

Мітки (LABEL) і що з ними робить звіт:
  baseline                — основна серія для сценаріїв a, b, c;
  scale-1, scale-2 …      — сценарій a з 1, 2 … інстансами в пулі (scale-3 = baseline, якщо окремого немає);
  cache-off, cache-cold   — сценарій a без кешу / з холодним кешем (warm = baseline);
  open                    — відкрита модель (constant-arrival-rate) для будь-якого сценарію.
  rw-single, rw-replica   — ЛР6: та сама серія на «Single Primary» (READ_FROM_REPLICA=false) і на
                            «Primary + Replica» — розділ Read Scaling Impact (будь-який сценарій).

Правила (README, розділ 10.5):
  SLO: p95 ≤ 500 мс і помилки < 1%.  Stable Throughput — найбільший RPS серед ступенів, що тримають SLO.
  Saturation Point — перший ступінь, де ефективність приросту (ΔRPS% / ΔVU%) < 0.5 і p95 зріс ≥ 1.5×
  відносно попереднього ступеня (або порушено SLO).
"""

import json
import sys
from html import escape
from math import log10
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "load-tests" / "results"
DOCS = ROOT / "docs"
REPORT = ROOT / "load-tests" / "REPORT.md"
README = ROOT / "README.md"
START, END = "<!-- LR5-RESULTS:START -->", "<!-- LR5-RESULTS:END -->"
START6, END6 = "<!-- LR6-RESULTS:START -->", "<!-- LR6-RESULTS:END -->"

SLO_P95_MS = 500.0
SLO_ERRORS_PCT = 1.0
KNEE_EFFICIENCY = 0.5  # RPS росте менш ніж наполовину пропорційно до навантаження…
KNEE_P95_GROWTH = 1.5  # …і водночас p95 зріс щонайменше в 1.5 раза: черги вже формуються

NAMES = {"a": "A · Read-Intensive", "b": "B · Write-Intensive", "c": "C · Complex Workflow"}


# --------------------------------------- Дані ---------------------------------------


def load_results() -> dict[tuple[str, str], dict]:
    runs = {}
    for path in sorted(RESULTS.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Пропускаю {path.name}: {exc}")
            continue
        runs[(data["scenario"], data["label"])] = data
    return runs


def fmt(value, digits: int = 1, suffix: str = "") -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        text = f"{value:,.{digits}f}".replace(",", " ")
    else:
        text = f"{value:,}".replace(",", " ")
    return text + suffix


def meets_slo(stage: dict) -> bool:
    return (stage["p95"] or 0) <= SLO_P95_MS and (stage["error_rate"] or 0) < SLO_ERRORS_PCT


def analyse(run: dict) -> dict:
    """Ефективність приросту по ступенях, точка насичення, стабільна пропускна здатність."""
    stages = run["stages"]
    rows = []
    knee = None
    for i, s in enumerate(stages):
        eff = None
        if i > 0 and stages[i - 1]["rps"]:
            rps_gain = (s["rps"] - stages[i - 1]["rps"]) / stages[i - 1]["rps"]
            load_gain = (s["level"] - stages[i - 1]["level"]) / stages[i - 1]["level"]
            eff = rps_gain / load_gain if load_gain else None
        slo = meets_slo(s)
        p95_growth = (s["p95"] or 0) / stages[i - 1]["p95"] if i > 0 and stages[i - 1]["p95"] else 1.0
        flat = eff is not None and eff < KNEE_EFFICIENCY and p95_growth >= KNEE_P95_GROWTH
        if knee is None and i > 0 and (flat or not slo):
            knee = s
        rows.append({**s, "efficiency": eff, "slo": slo})
    stable = max((r for r in rows if r["slo"]), key=lambda r: r["rps"], default=None)
    return {"rows": rows, "knee": knee, "stable": stable}


def bottleneck(run: dict, stage: dict | None) -> str:
    """Евристика за метриками моніторингу БД на ступені насичення (підтвердити docker stats)."""
    if stage is None:
        return "у межах тесту не досягнуто — збільш LEVELS (наприклад, 300,400)"
    db = stage["db"]
    env = run.get("env") or {}
    pool = env.get("db_pool") or {"pool_size": 10, "max_overflow": 10}
    pool_cap = pool["pool_size"] + pool["max_overflow"]
    max_conn = (env.get("postgres") or {}).get("max_connections", 100)
    hits = stage.get("cache_hit_ratio")
    if (db.get("pool_checked_out_max") or 0) >= pool_cap:
        return f"DB Connection Pool Exhaustion: пул інстансу зайнятий повністю ({db['pool_checked_out_max']}/{pool_cap})"
    if (db.get("connections_max") or 0) >= 0.9 * max_conn:
        return f"ліміт з'єднань PostgreSQL ({db['connections_max']}/{max_conn} max_connections)"
    if (db.get("lock_waits_max") or 0) >= 2:
        return (
            f"Lock Contention у PostgreSQL: до {db['lock_waits_max']} запитів одночасно чекають на блокування"
        )
    if (db.get("active_avg") or 0) >= 4:
        return (
            f"PostgreSQL (CPU / I/O): у середньому {fmt(db['active_avg'], 1)} запитів одночасно виконуються в БД, "
            f"{fmt(db.get('xact_rate'), 0)} транзакцій/с"
        )
    if hits is not None and hits >= 90:
        return (
            f"CPU реплік API: {fmt(hits, 1)}% відповідей із кешу, БД майже не працює "
            f"({fmt(db.get('active_avg'), 1)} активних запитів) — межа в обробці HTTP і JSON у Python-процесах"
        )
    return (
        f"CPU реплік API та черга HAProxy (maxconn 16 на вузол): БД не перевантажена "
        f"({fmt(db.get('active_avg'), 1)} активних запитів, пул ≤ {db.get('pool_checked_out_max')})"
    )


def env_line(run: dict) -> str:
    env = run.get("env") or {}
    pg = env.get("postgres") or {}
    pool = env.get("db_pool") or {}
    cont = env.get("container") or {}
    cache = env.get("cache") or {}
    parts = [
        f"інстансів API у пулі: **{env.get('instances_up', '?')}** ({env.get('lb_backend') or '?'})",
        f"ліміти: {env.get('limits') or '—'}",
        f"Docker VM: {cont.get('host_cpus', '?')} CPU / {fmt(cont.get('host_memory_mb'), 0)} MB",
        f"пул БД на інстанс: {pool.get('pool_size', '?')} + {pool.get('max_overflow', '?')} overflow",
        f"PostgreSQL {str(pg.get('version', '?')).split()[0]}: max_connections {pg.get('max_connections', '?')}, "
        f"shared_buffers {pg.get('shared_buffers', '?')}",
        f"кеш: {cache.get('status', '?')}, {cache.get('maxmemory', '?')}, {cache.get('policy', '?')}",
        f"топологія БД: {env.get('db_topology', 'single-primary')}",
        f"think time {run['think_seconds']} с ±50%, warm-up {fmt(run['warmup_seconds'], 0)} с, "
        f"ступінь {fmt(run['stage_seconds'], 0)} с",
    ]
    return " · ".join(parts)


# ------------------------------------- Таблиці ---------------------------------------


def stage_table(run: dict, extra_db: bool = False) -> str:
    a = analyse(run)
    unit = "Target RPS" if run["model"] == "open" else "Навантаження (VUs)"
    head = f"| {unit} | Throughput (RPS) | Avg, мс | p50, мс | p95, мс | p99 (Tail), мс | Error Rate | Ефективність приросту |"
    sep = "|---|---|---|---|---|---|---|---|"
    if extra_db:
        head += " Кеш HIT | БД, транз./с | Пул БД max |"
        sep += "---|---|---|"
    if run["model"] == "open":
        head += " Dropped iterations |"
        sep += "---|"
    lines = [head, sep]
    for r in a["rows"]:
        mark = " ⚠" if a["knee"] is r else ""
        eff = "—" if r["efficiency"] is None else f"{r['efficiency']:.2f}"
        line = (
            f"| {r['level']}{mark} | {fmt(r['rps'])} | {fmt(r['avg'])} | {fmt(r['p50'])} | {fmt(r['p95'])} | "
            f"{fmt(r['p99'])} | {fmt(r['error_rate'], 2, '%')} | {eff} |"
        )
        if extra_db:
            line += (
                f" {fmt(r.get('cache_hit_ratio'), 1, '%')} | {fmt(r['db'].get('xact_rate'), 0)} | "
                f"{fmt(r['db'].get('pool_checked_out_max'))} |"
            )
        if run["model"] == "open":
            line += f" {fmt(r.get('dropped_iterations'))} |"
        lines.append(line)
    return "\n".join(lines)


def endpoints_table(run: dict) -> str:
    rows = [e for e in run.get("endpoints", []) if e["count"]]
    if not rows:
        return ""
    lines = [
        "| Крок / ендпоінт | Запитів | Avg, мс | p50, мс | p95, мс | p99, мс |",
        "|---|---|---|---|---|---|",
    ]
    for e in sorted(rows, key=lambda x: -(x["p95"] or 0)):
        lines.append(
            f"| `{e['name']}` | {fmt(e['count'])} | {fmt(e['avg'])} | {fmt(e['p50'])} | {fmt(e['p95'])} | {fmt(e['p99'])} |"
        )
    return "\n".join(lines)


# -------------------------------------- Графіки --------------------------------------
# Перші три категоріальні слоти довідкової палітри (перевірено validate_palette.js: CVD ΔE ≥ 12.6,
# обидві теми). Контраст двох слотів у світлій темі < 3:1 → лінії підписані прямо, поруч — таблиця.

COLORS = [("#257de0", "#338ced"), ("#f47230", "#e76624"), ("#00b894", "#00a888")]
MARKERS = ["circle", "square", "triangle"]  # друге кодування: серію видно й без кольору


def _marker(kind: str, x: float, y: float, cls: str, title: str) -> str:
    t = f"<title>{escape(title)}</title>"
    if kind == "square":
        return (
            f'<rect class="{cls} mk" x="{x - 4:.1f}" y="{y - 4:.1f}" width="8" height="8" rx="1.5">{t}</rect>'
        )
    if kind == "triangle":
        pts = f"{x:.1f},{y - 5:.1f} {x + 5:.1f},{y + 4:.1f} {x - 5:.1f},{y + 4:.1f}"
        return f'<polygon class="{cls} mk" points="{pts}">{t}</polygon>'
    return f'<circle class="{cls} mk" cx="{x:.1f}" cy="{y:.1f}" r="4.5">{t}</circle>'


def _nice_ticks(v: float) -> list[float]:
    """0 і 4–5 «круглих» поділок (крок 1/2/2.5/5 × 10^k), що покривають максимум."""
    if v <= 0:
        return [0.0, 0.25, 0.5, 0.75, 1.0]
    raw = v / 4
    mag = 10 ** int(log10(raw)) if raw >= 1 else 10 ** (int(log10(raw)) - 1)
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    count = int(-(-v // step))
    return [step * k for k in range(count + 1)]


def svg_chart(title: str, subtitle: str, panels: list[dict], x_label: str) -> str:
    """Small multiples: кожна панель — свої серії, одна вісь Y (без подвійних осей)."""
    pw = 620 if len(panels) == 1 else 330  # ширина області побудови панелі
    ph = 250
    ml, mr, mt, mb, gap = 62, 118, 118, 46, 30  # mr — місце під прямі підписи ліній
    width = ml + len(panels) * (pw + mr) + (len(panels) - 1) * gap
    height = mt + ph + mb
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'font-family="Inter, Segoe UI, Helvetica, Arial, sans-serif" role="img" aria-label="{escape(title)}">',
        "<style>"
        ".bg{fill:#ffffff}.t1{fill:#191919}.t2{fill:#666666}.grid{stroke:#ebebeb}.axis{stroke:#bdbdbd}"
        ".knee{stroke:#8a8a8a}.s0{stroke:#257de0;fill:#257de0}.s1{stroke:#f47230;fill:#f47230}"
        ".s2{stroke:#00b894;fill:#00b894}.ln{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}"
        ".mk{stroke:#ffffff;stroke-width:2}"
        "@media (prefers-color-scheme: dark){.bg{fill:#191919}.t1{fill:#efefef}.t2{fill:#9c9c9c}"
        ".grid{stroke:#2e2e2e}.axis{stroke:#555555}.knee{stroke:#8a8a8a}.s0{stroke:#338ced;fill:#338ced}"
        ".s1{stroke:#e76624;fill:#e76624}.s2{stroke:#00a888;fill:#00a888}.mk{stroke:#191919}}"
        "</style>",
        f'<rect class="bg" width="{width}" height="{height}" rx="8"/>',
        f'<text class="t1" x="{ml}" y="28" font-size="16" font-weight="600">{escape(title)}</text>',
        f'<text class="t2" x="{ml}" y="48" font-size="12">{escape(subtitle)}</text>',
    ]
    # Легенда (≥ 2 серії): одна на весь графік, над панелями.
    names = []
    for p in panels:
        for name in p["series"]:
            if name not in names:
                names.append(name)
    if len(names) >= 2:
        lx = ml
        for i, name in enumerate(names):
            cls = f"s{i % 3}"
            out.append(_marker(MARKERS[i % 3], lx + 5, 70, cls, name))
            out.append(f'<text class="t1" x="{lx + 14}" y="74" font-size="12">{escape(name)}</text>')
            lx += 24 + 7 * len(name)
    for pi, panel in enumerate(panels):
        x0 = ml + pi * (pw + mr + gap)
        levels = panel["levels"]
        series = panel["series"]
        log = panel.get("log", False)
        all_y = [y for pts in series.values() for _, y in pts if y is not None and (y > 0 or not log)]
        if log:
            lo = 10 ** int(log10(min(all_y))) if all_y else 1
            hi = 10 ** (int(log10(max(all_y))) + 1) if all_y else 10
            ticks = []
            t = lo
            while t <= hi:
                ticks.append(t)
                t *= 10

            def ypos(v, lo=lo, hi=hi):
                return mt + ph - (log10(max(v, lo)) - log10(lo)) / (log10(hi) - log10(lo)) * ph
        else:
            ticks = _nice_ticks(max(all_y) if all_y else 1)
            hi = ticks[-1]

            def ypos(v, hi=hi):
                return mt + ph - v / hi * ph

        def xpos(level, levels=levels, x0=x0):
            return x0 + (levels.index(level) + 0.5) / len(levels) * pw

        if len(panels) > 1 or panel.get("title"):
            out.append(
                f'<text class="t1" x="{x0}" y="{mt - 26}" font-size="13" font-weight="600">{escape(panel["title"])}</text>'
            )
        for t in ticks:
            y = ypos(t)
            out.append(
                f'<line class="grid" x1="{x0}" x2="{x0 + pw}" y1="{y:.1f}" y2="{y:.1f}" stroke-width="1"/>'
            )
            label = fmt(float(t), 0) if t >= 10 or t == 0 else fmt(float(t), 1)
            out.append(
                f'<text class="t2" x="{x0 - 8}" y="{y + 4:.1f}" font-size="11" text-anchor="end">{label}</text>'
            )
        out.append(
            f'<line class="axis" x1="{x0}" x2="{x0 + pw}" y1="{mt + ph}" y2="{mt + ph}" stroke-width="1"/>'
        )
        for lv in levels:
            out.append(
                f'<text class="t2" x="{xpos(lv):.1f}" y="{mt + ph + 18}" font-size="11" text-anchor="middle">{lv}</text>'
            )
        out.append(
            f'<text class="t2" x="{x0 + pw / 2}" y="{mt + ph + 38}" font-size="11" text-anchor="middle">{escape(x_label)}</text>'
        )
        out.append(
            f'<text class="t2" x="{x0}" y="{mt - 10}" font-size="11">{escape(panel["y_label"])}'
            f"{' (логарифмічна шкала)' if log else ''}</text>"
        )
        if panel.get("knee") in levels:
            kx = xpos(panel["knee"])
            out.append(
                f'<line class="knee" x1="{kx:.1f}" x2="{kx:.1f}" y1="{mt}" y2="{mt + ph}" stroke-width="1" stroke-dasharray="4 4"/>'
            )
            out.append(f'<text class="t2" x="{kx + 4:.1f}" y="{mt + 12}" font-size="11">насичення</text>')
        label_slots = []
        for i, name in enumerate(names):
            if name not in series:
                continue
            pts = [(lv, y) for lv, y in series[name] if y is not None and (y > 0 or not log)]
            if not pts:
                continue
            cls = f"s{i % 3}"
            path = " ".join(
                f"{'M' if k == 0 else 'L'}{xpos(lv):.1f},{ypos(y):.1f}" for k, (lv, y) in enumerate(pts)
            )
            out.append(f'<path class="{cls} ln" d="{path}"/>')
            for lv, y in pts:
                tip = f"{name}: {fmt(float(y), 1)} {panel['unit']} при {lv} {panel.get('x_unit', '')}".strip()
                out.append(_marker(MARKERS[i % 3], xpos(lv), ypos(y), cls, tip))
            # Пряма підписка в кінці лінії (≤ 4 серії), з рознесенням, щоб не накладались.
            ly = ypos(pts[-1][1])
            for prev in label_slots:
                if abs(ly - prev) < 14:
                    ly = prev + 14
            label_slots.append(ly)
            out.append(
                f'<text class="t1" x="{xpos(pts[-1][0]) + 10:.1f}" y="{ly + 4:.1f}" font-size="11">{escape(name)}</text>'
            )
    out.append("</svg>")
    return "\n".join(out)


def write_svg(name: str, content: str) -> str:
    DOCS.mkdir(exist_ok=True)
    (DOCS / name).write_text(content, encoding="utf-8")
    return f"docs/{name}"


# --------------------------------------- Звіт ---------------------------------------


def build(runs: dict) -> tuple[str, list[str]]:
    md: list[str] = []
    charts: list[str] = []
    base = {sc: runs[(sc, "baseline")] for sc in "abc" if (sc, "baseline") in runs}
    if not base:
        return (
            "_Ще немає результатів `baseline`. Запусти сценарії (розділ 10.8), потім `docker compose run --rm report`._",
            charts,
        )

    first = next(iter(base.values()))
    analyses = {sc: analyse(r) for sc, r in base.items()}
    md += ["### Середовище, на якому знято результати", "", env_line(first), ""]
    md.append(
        f"_Згенеровано `load-tests/report.py` з `load-tests/results/*.json`. SLO: p95 ≤ {SLO_P95_MS:.0f} мс, "
        f"помилки < {SLO_ERRORS_PCT:.0f}%. ⚠ — точка насичення (ефективність приросту < {KNEE_EFFICIENCY} і p95 ×{KNEE_P95_GROWTH}+, або порушено SLO)._"
    )
    md.append("")

    # 1. Таблиці по сценаріях
    for sc, run in base.items():
        a = analyses[sc]
        md += [f"#### Сценарій {NAMES[sc]}", "", stage_table(run, extra_db=True), ""]
        knee = a["knee"]
        stable = a["stable"]
        md.append(
            f"Стабільно (SLO виконано): до **{fmt(stable['rps']) if stable else '—'} RPS** "
            f"({stable['level'] if stable else '—'} VUs). Насичення: **{knee['level'] if knee else 'не досягнуто'}"
            f"{' VUs' if knee else ''}**. Вузьке місце: {bottleneck(run, knee)}."
        )
        ep = endpoints_table(run)
        if ep:
            md += [
                "",
                "<details><summary>Затримка по ендпоінтах / кроках (за весь тест)</summary>",
                "",
                ep,
                "",
                "</details>",
            ]
        md.append("")

    # 2. Графіки базової серії
    levels = first["stages"] and [s["level"] for s in first["stages"]]
    series_rps = {NAMES[sc]: [(s["level"], s["rps"]) for s in r["stages"]] for sc, r in base.items()}
    charts.append(
        write_svg(
            "lr5-throughput.svg",
            svg_chart(
                "Throughput: скільки запитів/с витримує система",
                "Ступеневе навантаження, закрита модель (VUs). Плато = точка насичення.",
                [
                    {
                        "title": "",
                        "levels": levels,
                        "series": series_rps,
                        "y_label": "RPS",
                        "unit": "RPS",
                        "x_unit": "VUs",
                    }
                ],
                "віртуальні користувачі (VUs)",
            ),
        )
    )
    panels = []
    for sc, r in base.items():
        panels.append(
            {
                "title": NAMES[sc],
                "levels": [s["level"] for s in r["stages"]],
                "series": {
                    "p50": [(s["level"], s["p50"]) for s in r["stages"]],
                    "p95": [(s["level"], s["p95"]) for s in r["stages"]],
                    "p99": [(s["level"], s["p99"]) for s in r["stages"]],
                },
                "y_label": "затримка, мс",
                "unit": "мс",
                "x_unit": "VUs",
                "log": True,
                "knee": analyses[sc]["knee"]["level"] if analyses[sc]["knee"] else None,
            }
        )
    charts.append(
        write_svg(
            "lr5-latency.svg",
            svg_chart(
                "Latency Percentiles: медіана проти «хвоста»",
                "p50 — типовий користувач, p99 — 1% найповільніших. Розрив росте під навантаженням.",
                panels,
                "VUs",
            ),
        )
    )
    series_err = {NAMES[sc]: [(s["level"], s["error_rate"]) for s in r["stages"]] for sc, r in base.items()}
    charts.append(
        write_svg(
            "lr5-errors.svg",
            svg_chart(
                "Error Rate: частка невдалих запитів",
                "5xx, таймаути й обриви з'єднань. SLO: < 1%.",
                [
                    {
                        "title": "",
                        "levels": levels,
                        "series": series_err,
                        "y_label": "помилки, %",
                        "unit": "%",
                        "x_unit": "VUs",
                    }
                ],
                "віртуальні користувачі (VUs)",
            ),
        )
    )
    md += ["#### Графіки", ""] + [f"![{Path(c).stem}]({c})" for c in charts] + [""]

    # 3. Масштабування 1 vs N
    scale = {}
    for (sc, label), run in runs.items():
        if sc == "a" and label.startswith("scale-"):
            scale[int(label.split("-")[1])] = run
    if scale and "a" in base and max(scale) < 3:
        scale.setdefault(base["a"]["env"].get("instances_up") or 3, base["a"])
    if len(scale) >= 2:
        n1 = min(scale)
        md += ["### Scaling Impact Analysis: 1 vs N інстансів (сценарій A)", ""]
        md += [
            "| Інстансів | Max RPS | p95 на макс. ступені, мс | p99 на макс. ступені, мс | Насичення, VUs | Scalability Efficiency |"
        ]
        md += ["|---|---|---|---|---|---|"]
        rps1 = max(s["rps"] for s in scale[n1]["stages"])
        for n in sorted(scale):
            st = scale[n]["stages"]
            top = max(st, key=lambda s: s["rps"])
            knee = analyse(scale[n])["knee"]
            eff = top["rps"] / (n / n1 * rps1) if rps1 else None
            md.append(
                f"| {n} | {fmt(top['rps'])} | {fmt(st[-1]['p95'])} | {fmt(st[-1]['p99'])} | "
                f"{knee['level'] if knee else '—'} | {fmt(eff * 100 if eff else None, 0, '%')} |"
            )
        md += [
            "",
            "Scalability Efficiency = RPS(N) / (N × RPS(1)): 100% — ідеально лінійне масштабування.",
            "",
        ]
        sc_series = {
            f"{n} інстанс(и)": [(s["level"], s["rps"]) for s in scale[n]["stages"]] for n in sorted(scale)[:3]
        }
        charts.append(
            write_svg(
                "lr5-scaling.svg",
                svg_chart(
                    "Scaling Impact: 1 vs N інстансів API",
                    "Сценарій A, однакові ліміти CPU/RAM на кожну репліку.",
                    [
                        {
                            "title": "",
                            "levels": levels,
                            "series": sc_series,
                            "y_label": "RPS",
                            "unit": "RPS",
                            "x_unit": "VUs",
                        }
                    ],
                    "віртуальні користувачі (VUs)",
                ),
            )
        )
        md += [f"![lr5-scaling]({charts[-1]})", ""]

    # 4. Кеш: off / cold / warm
    modes = {}
    if ("a", "cache-off") in runs:
        modes["Кеш вимкнено"] = runs[("a", "cache-off")]
    if ("a", "cache-cold") in runs:
        modes["Холодний кеш"] = runs[("a", "cache-cold")]
    if "a" in base:
        modes["Теплий кеш"] = base["a"]
    if len(modes) >= 2:
        md += ["### Caching Impact Analysis (сценарій A)", ""]
        md += [
            "| Режим | Ступінь, VUs | RPS | p50, мс | p95, мс | p99, мс | Кеш HIT | БД, транз./с | Рядків БД/с |"
        ]
        md += ["|---|---|---|---|---|---|---|---|---|"]
        for name, run in modes.items():
            for s in run["stages"]:
                md.append(
                    f"| {name} | {s['level']} | {fmt(s['rps'])} | {fmt(s['p50'])} | {fmt(s['p95'])} | {fmt(s['p99'])} | "
                    f"{fmt(s.get('cache_hit_ratio'), 1, '%')} | {fmt(s['db'].get('xact_rate'), 0)} | "
                    f"{fmt(s['db'].get('tuple_rate'), 0)} |"
                )
        md.append("")
        names_m = list(modes)[:3]
        charts.append(
            write_svg(
                "lr5-cache.svg",
                svg_chart(
                    "Caching Impact: затримка і навантаження на PostgreSQL",
                    "Сценарій A: кеш вимкнено (X-Cache-Bypass), холодний (очищено перед тестом), теплий (після warm-up).",
                    [
                        {
                            "title": "Затримка p95",
                            "levels": levels,
                            "series": {
                                n: [(s["level"], s["p95"]) for s in modes[n]["stages"]] for n in names_m
                            },
                            "y_label": "p95, мс",
                            "unit": "мс",
                            "x_unit": "VUs",
                            "log": True,
                        },
                        {
                            "title": "Навантаження на PostgreSQL",
                            "levels": levels,
                            "series": {
                                n: [(s["level"], s["db"].get("xact_rate")) for s in modes[n]["stages"]]
                                for n in names_m
                            },
                            "y_label": "транзакцій за секунду",
                            "unit": "транз./с",
                            "x_unit": "VUs",
                        },
                    ],
                    "VUs",
                ),
            )
        )
        md += [f"![lr5-cache]({charts[-1]})", ""]

    # 5. Відкрита модель (Coordinated Omission)
    for sc in "abc":
        if (sc, "open") in runs:
            md += [
                f"### Відкрита модель (constant-arrival-rate), сценарій {NAMES[sc]}",
                "",
                stage_table(runs[(sc, "open")]),
                "",
            ]

    # 6. Картка Baseline
    md += ["### System Performance Baseline", "", "```", baseline_card(base, analyses), "```", ""]
    return "\n".join(md), charts


def replication_section(runs: dict) -> tuple[str, list[str]]:
    """ЛР6: Single Primary vs Primary + Replica на тих самих сценаріях і ступенях навантаження."""
    pairs = [sc for sc in "abc" if (sc, "rw-single") in runs and (sc, "rw-replica") in runs]
    if not pairs:
        return (
            "_Ще немає пари прогонів `rw-single` / `rw-replica`. Порядок — README, розділ 11.8, "
            "потім `docker compose run --rm report`._",
            [],
        )
    md, charts = [], []
    md += ["### Середовище", "", env_line(runs[(pairs[0], "rw-replica")]), ""]
    for sc in pairs:
        single, replica = runs[(sc, "rw-single")], runs[(sc, "rw-replica")]
        cache_mode = "без кешу (X-Cache-Bypass)" if replica.get("cache") == "off" else "з кешем"
        md += [f"### Read Scaling Impact — сценарій {NAMES[sc]}, {cache_mode}", ""]
        md += [
            "| VUs | RPS: 1 вузол → 2 | p95, мс: 1 вузол → 2 | p99, мс: 1 вузол → 2 | Помилки, % | "
            "Primary, транз./с: 1 → 2 | Replica, транз./с | Лаг реплікації max, мс |"
        ]
        md += ["|---|---|---|---|---|---|---|---|"]
        by_level = {s["level"]: s for s in single["stages"]}
        for r in replica["stages"]:
            s0 = by_level.get(r["level"])
            if not s0:
                continue
            md.append(
                f"| {r['level']} | {fmt(s0['rps'])} → **{fmt(r['rps'])}** | {fmt(s0['p95'])} → **{fmt(r['p95'])}** | "
                f"{fmt(s0['p99'])} → **{fmt(r['p99'])}** | {fmt(s0['error_rate'], 2)} → {fmt(r['error_rate'], 2)} | "
                f"{fmt(s0['db'].get('xact_rate'), 0)} → {fmt(r['db'].get('xact_rate'), 0)} | "
                f"{fmt(r['db'].get('replica_xact_rate'), 0)} | {fmt(r['db'].get('replication_lag_ms_max'), 1)} |"
            )
        a0, a1 = analyse(single), analyse(replica)
        st0, st1 = a0["stable"], a1["stable"]
        if st0 and st1 and st0["rps"]:
            gain = (st1["rps"] / st0["rps"] - 1) * 100
            md += [
                "",
                f"Stable Throughput (SLO p95 ≤ {SLO_P95_MS:.0f} мс): **{fmt(st0['rps'])} → {fmt(st1['rps'])} RPS** "
                f"({gain:+.0f}%). Saturation Point: {a0['knee']['level'] if a0['knee'] else 'не досягнуто'} → "
                f"{a1['knee']['level'] if a1['knee'] else 'не досягнуто'} VUs.",
            ]
        md.append("")
        levels = [s["level"] for s in replica["stages"]]
        series = {"Single Primary": single, "Primary + Replica": replica}
        charts.append(
            write_svg(
                f"lr6-read-scaling-{sc}.svg",
                svg_chart(
                    f"Read Scaling Impact: сценарій {NAMES[sc]}",
                    f"Та сама серія навантаження на одному вузлі БД і на primary + репліці, {cache_mode}.",
                    [
                        {
                            "title": "Пропускна здатність",
                            "levels": levels,
                            "series": {
                                n: [(s["level"], s["rps"]) for s in r["stages"]] for n, r in series.items()
                            },
                            "y_label": "RPS",
                            "unit": "RPS",
                            "x_unit": "VUs",
                        },
                        {
                            "title": "Затримка p95",
                            "levels": levels,
                            "series": {
                                n: [(s["level"], s["p95"]) for s in r["stages"]] for n, r in series.items()
                            },
                            "y_label": "p95, мс",
                            "unit": "мс",
                            "x_unit": "VUs",
                            "log": True,
                        },
                        {
                            "title": "Транзакцій на primary",
                            "levels": levels,
                            "series": {
                                n: [(s["level"], s["db"].get("xact_rate")) for s in r["stages"]]
                                for n, r in series.items()
                            },
                            "y_label": "транз./с",
                            "unit": "транз./с",
                            "x_unit": "VUs",
                        },
                    ],
                    "VUs",
                ),
            )
        )
        md += [f"![lr6-read-scaling-{sc}]({charts[-1]})", ""]
    return "\n".join(md), charts


def baseline_card(base: dict, analyses: dict) -> str:
    first = next(iter(base.values()))
    env = first.get("env") or {}
    pg = env.get("postgres") or {}
    pool = env.get("db_pool") or {}

    # Критичний сценарій — найменша стабільна пропускна здатність (раніше за всіх насичується).
    def stable_rps(sc):
        st = analyses[sc]["stable"]
        return st["rps"] if st else 0

    critical = min(base, key=stable_rps)
    crit_a = analyses[critical]
    lines = ["=== SYSTEM PERFORMANCE BASELINE ==="]
    lines.append(
        f"Environment Config:  {env.get('instances_up', '?')} × API ({env.get('limits') or 'ліміти не задано'}), "
        f"pool {pool.get('pool_size', '?')}+{pool.get('max_overflow', '?')}/інстанс, "
        f"PostgreSQL {str(pg.get('version', '?')).split()[0]} (max_connections {pg.get('max_connections', '?')}, "
        f"shared_buffers {pg.get('shared_buffers', '?')}), Redis-кеш {(env.get('cache') or {}).get('policy', '?')}"
    )
    for sc in base:
        a = analyses[sc]
        st, knee = a["stable"], a["knee"]
        lines.append(f"--- {NAMES[sc]}")
        lines.append(
            f"  Stable Throughput: {fmt(st['rps']) + ' RPS @ ' + str(st['level']) + ' VUs' if st else '—'}"
        )
        lines.append(
            f"  Saturation Point:  {str(knee['level']) + ' VUs (' + fmt(knee['rps']) + ' RPS)' if knee else 'не досягнуто'}"
        )
        if st:
            lines.append(
                f"  p95 / p99 Latency: {fmt(st['p95'])} / {fmt(st['p99'])} мс (стабільне навантаження)"
            )
        worst = knee or base[sc]["stages"][-1]
        lines.append(
            f"  Error Rate:        {fmt(worst['error_rate'], 2, '%')} на {'точці насичення' if knee else 'макс. ступені'}"
        )
    lines.append(f"Critical Scenario:   {NAMES[critical]}")
    lines.append(f"Primary Bottleneck:  {bottleneck(base[critical], crit_a['knee'])}")
    return "\n".join(lines)


def update_readme(section: str, start: str = START, end: str = END) -> bool:
    if not README.exists():
        return False
    text = README.read_text(encoding="utf-8")
    if start not in text or end not in text:
        return False
    before, rest = text.split(start, 1)
    _, after = rest.split(end, 1)
    README.write_text(f"{before}{start}\n{section}\n{end}{after}", encoding="utf-8")
    return True


def main() -> int:
    runs = load_results()
    if not runs:
        print(f"Немає результатів у {RESULTS}. Спершу: docker compose run --rm k6 run scenario-a-read.js")
        return 1
    section, charts = build(runs)
    section6, charts6 = replication_section(runs)
    charts += charts6
    REPORT.write_text(
        "# ЛР5 — результати навантажувального тестування\n\n"
        + section
        + "\n\n## ЛР6 — Single Primary vs Primary + Replica\n\n"
        + section6
        + "\n",
        encoding="utf-8",
    )
    print(f"Знайдено прогонів: {len(runs)} → {', '.join(f'{s}-{lbl}' for s, lbl in sorted(runs))}")
    print("Звіт: load-tests/REPORT.md")
    for c in charts:
        print(f"Графік: {c}")
    print(
        "README.md: таблиці оновлено (розділ 10.6)"
        if update_readme(section)
        else "README.md: маркери не знайдено"
    )
    if update_readme(section6, START6, END6):
        print("README.md: порівняння топологій оновлено (розділ 11.8)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

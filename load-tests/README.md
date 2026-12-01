# load-tests — навантажувальні тести WatchTrack (ЛР5)

Інструмент: [k6](https://grafana.com/docs/k6/) в контейнері `grafana/k6` (сервіс `k6` у `docker-compose.yml`, профіль `tools`).
Повний опис методики, середовища й результатів — у головному [README, розділ 10](../README.md#10-лр5-навантажувальне-тестування-та-performance-baseline).

| Файл | Що це |
|---|---|
| `scenario-a-read.js` | Scenario A — Read-Intensive: сторінки тайтлів, сезони, каталог, тренди, пошук |
| `scenario-b-write.js` | Scenario B — Write-Intensive: відмітки серій, оцінки, нові тайтли |
| `scenario-c-workflow.js` | Scenario C — Complex Workflow: 7 кроків «ночі прем'єри» від імені користувача |
| `lib/common.js` | warm-up і ступені VUs, моніторинг БД, метрики по ступенях, запис результату |
| `report.py` | таблиці, графіки `docs/lr5-*.svg`, картка Performance Baseline → `REPORT.md` і README |
| `results/` | `<сценарій>-<мітка>.json` — результат кожного прогону |

```bash
docker compose run --rm k6 run scenario-a-read.js                    # baseline
docker compose run --rm k6 run -e CACHE=off scenario-a-read.js       # без кешу
docker compose run --rm k6 run -e LABEL=scale-1 scenario-a-read.js   # після lbctl disable api-2/api-3
docker compose run --rm k6 run -e MODEL=open -e LABEL=open scenario-a-read.js
# ЛР6: та сама серія на Primary + Replica і на Single Primary (READ_FROM_REPLICA=false) — README, розділ 11.8
docker compose run --rm k6 run -e CACHE=off -e LABEL=rw-replica scenario-a-read.js
docker compose run --rm k6 run -e CACHE=off -e LABEL=rw-single scenario-a-read.js
docker compose run --rm report                                        # звіт
```

Параметри (`-e KEY=value`): `LEVELS=10,25,50,100,200`, `STAGE_DURATION=30s`, `WARMUP=20s`, `THINK=0.1`,
`CACHE=on|off`, `FLUSH=1`, `MODEL=closed|open`, `LABEL=baseline`, `USERS=200`.

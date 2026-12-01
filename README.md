# WatchTrack — трекер фільмів і серіалів

Курс «Інженерія високонавантажених систем». Один проєкт на всі лабораторні роботи.

| ЛР | Тема | Де в README |
|---|---|---|
| 1 | System Design та базовий прототип | розділи 2–6 |
| 2 | Stateless-архітектура та винесення стану | розділ 7 |
| 3 | Горизонтальне масштабування та балансування навантаження | розділ 8, оновлені 1, 3, 5 |
| 4 | Розподілене кешування (Distributed Caching) та узгодженість даних | розділ 9, оновлені 1, 3, 5, 6 |
| 5 | Навантажувальне тестування (Load & Performance Baseline) | розділ 10, оновлені 1, 3 |
| 6 | Реплікація баз даних та Read/Write Separation | **розділ 11**, оновлені 1, 3 |

WatchTrack — вебсервіс, де користувач веде облік переглянутого: які фільми й серіали дивиться, на якій серії зупинився, що планує. Він ставить оцінки, бачить свою статистику, а на головній показуються тренди.

**Стек:** Python 3.13 · FastAPI · SQLAlchemy 2 (async) + asyncpg · PostgreSQL 16 (primary + streaming-репліка) · Redis 7 (сесії + окремий кеш) · HAProxy 2.8 · Alembic · Docker Compose · k6 (навантажувальні тести)

---

## Зміст
1. [Швидкий старт](#1-швидкий-старт)
2. [Доменний аналіз](#2-доменний-аналіз)
3. [Специфікація API](#3-специфікація-api)
4. [Піковий сценарій навантаження](#4-піковий-сценарій-навантаження-high-load-scenario)
5. [Архітектура](#5-архітектура)
6. [Аналіз вузьких місць](#6-аналіз-вузьких-місць-bottleneck-analysis)
7. [ЛР2: Stateless-архітектура](#7-лр2-stateless-архітектура)
8. [ЛР3: Горизонтальне масштабування та балансування](#8-лр3-горизонтальне-масштабування-та-балансування)
9. [ЛР4: Розподілене кешування](#9-лр4-розподілене-кешування)
10. [ЛР5: Навантажувальне тестування та Performance Baseline](#10-лр5-навантажувальне-тестування-та-performance-baseline)
11. [ЛР6: Реплікація БД та Read/Write Separation](#11-лр6-реплікація-баз-даних-та-readwrite-separation)
12. [Структура репозиторію](#12-структура-репозиторію)
13. [Розподіл відповідальності (RACI)](#13-розподіл-відповідальності-raci)

---

## 1. Швидкий старт

Потрібен лише **Docker Desktop** (Mac або Windows) з Docker Compose v2. Усі команди нижче однакові для Terminal на Mac і PowerShell на Windows.

```bash
git clone https://github.com/NazarFrazovir/Watchtrack.git
cd Watchtrack
docker compose up --build -d
```

Одна команда піднімає все середовище:
1. **PostgreSQL primary** `wt-db`, **репліку** `wt-db-replica` (ЛР6: при першому старті сама клонує primary і далі отримує потік WAL), **Redis** (сесії) і **Redis-кеш** `wt-cache` (ЛР4), після чого чекає, поки сховища стануть healthy;
2. одноразову задачу **migrate**: міграції (`alembic upgrade head`) і демо-дані, після чого задача завершується;
3. **три репліки API** (`api-1`, `api-2`, `api-3`) з одного образу;
4. балансувальник **HAProxy** — єдину точку входу.

```bash
docker compose ps        # migrate: Exited (0); api-1..3, db, db-replica, redis, cache: healthy; lb: running
```

Назовні відкритий **лише балансувальник** (ЛР3, інкапсуляція):

| Що | Адреса |
|---|---|
| **Єдина точка входу** (HAProxy) | http://localhost:8000 |
| Swagger UI | http://localhost:8000/docs |
| Статистика балансувальника (стан вузлів, розподіл) | http://localhost:8404 (лише з цього комп'ютера) |

Репліки API, PostgreSQL і обидва Redis живуть у внутрішній мережі `backend` (`internal: true`), тому з хоста їх не видно. Для розробки та демонстрацій ЛР2 є режим з прямими портами:

```bash
docker compose -f docker-compose.yml -f docker-compose.debug.yml up -d
```

| Режим debug | Адреса |
|---|---|
| api-1 / api-2 / api-3 напряму | http://localhost:8001 / 8002 / 8003 |
| PostgreSQL primary | `localhost:5433`, user/pass/db: `watchtrack` |
| PostgreSQL replica (ЛР6, read-only) | `localhost:5434`, user/pass/db: `watchtrack` |
| Redis (сесії) | `localhost:6380`, пароль: `watchtrack` |
| Redis-кеш (ЛР4) | `localhost:6381`, пароль: `watchtrack` |

**Демо-користувачі:** `alex`, `maria`, `ivan`, пароль `watchtrack`.

Порти, паролі, алгоритм балансування і ліміти CPU/RAM контейнерів (ЛР5) змінюються через `.env` (зразок у `.env.example`). Сума лімітів має вміщатися в ресурси Docker Desktop (Settings → Resources).

### Оновлення з попередньої ЛР

Між лабораторними змінюється набір сервісів і мереж (ЛР2: Nginx і підмережа зі статичними IP; ЛР3: HAProxy і внутрішня мережа; ЛР4: контейнер кешу `wt-cache`; ЛР6: репліка `wt-db-replica` і нові параметри primary). Тому після `git pull` спершу зупини старий стек. Прапорець `-v` **не** додавай, тоді дані залишаться:

```bash
docker compose down --remove-orphans
docker compose up --build -d
```

Задача migrate сама застосує нові міграції. Демо-користувачі з ЛР1 отримають пароль `watchtrack`.

### Перевірка збереження даних (persistence)

```bash
docker compose restart db redis       # перезапуск сховищ
docker compose down && docker compose up -d   # або повне пересоздання контейнерів
```

Дані лежать у named volumes `pgdata` (PostgreSQL) і `redisdata` (Redis, режим AOF), тому користувачі, списки й активні сесії зберігаються. Кеш (`wt-cache`) навмисно без volume: після перезапуску він порожній і заповнюється з БД (ЛР4, розділ 9.2). Повне очищення виконується лише явно: `docker compose down -v`.

### Якщо щось не працює

| Симптом | Що робити |
|---|---|
| `port is already allocated` (8000 або 8404) | Змінити порт у `.env` (`API_PORT`, `LB_STATS_PORT`; у debug-режимі ще `API1_PORT`…, `DB_PORT`, `REDIS_PORT`) |
| `network ... has active endpoints` або `needs to be recreated` | Запущений стек попередньої ЛР: `docker compose down --remove-orphans`, потім `up --build -d` |
| Контейнер `migrate` у стані `Exited (1)` | `docker compose logs migrate`. Найчастіше причина — старий стек ЛР1: виконай `docker compose down --remove-orphans` |
| Незрозумілі символи `[32m` у виводі скриптів (стара консоль Windows) | Запусти з вимкненими кольорами: `docker compose run --rm -e NO_COLOR=1 tester` |
| Після зміни `docker/haproxy/haproxy.cfg` нічого не змінилося | Конфіг вбудований в образ: `docker compose up --build -d lb` |
| У `scripts.lbctl status` вузол `DOWN` | `docker compose logs api-N`: найчастіше вузол ще стартує (≈5 с) або недоступна БД |
| Немає заголовка `X-Cache` у відповідях | Старий образ: `docker compose up --build -d` |
| Постійно `X-Cache: BYPASS` | Кеш не запущений: `docker compose ps cache`, `docker compose up -d cache` |
| `cache_demo`: 404 на `/lab/cache` | У `.env` вимкнено навчальні ендпоінти: `ENABLE_LAB_ENDPOINTS=true`, потім `docker compose up -d` |
| k6: `Каталог недоступний` або `connection refused` | Стек не запущений або ще стартує: `docker compose ps`, зачекай, поки `api-*` стануть healthy |
| k6: `/lab/env → 404` у звіті | `ENABLE_LAB_ENDPOINTS=true` у `.env`, потім `docker compose up -d` |
| `wt-db-replica` довго `starting` / `unhealthy` | Перший старт клонує всю БД (`pg_basebackup`): `docker compose logs -f db-replica`. Якщо клонування перервалося — `docker compose rm -sf db-replica && docker volume rm watchtrack_pgdata-replica`, потім `docker compose up -d db-replica` |
| Репліка: `no pg_hba.conf entry for replication connection` | Не змонтувався `docker/postgres/pg_hba.conf` (Windows: рядки CRLF): `git pull`, `git checkout -- docker/postgres`, `docker compose up -d --force-recreate db` |
| Записи повертають `503 read_only_mode` | Primary недоступний: `docker compose ps db`, `docker compose logs db`; після `docker compose up -d db` записи відновлюються за 1–5 с |
| `range of CPUs is from 0.01 to N, as there are only N CPUs available` | Docker Desktop має менше CPU, ніж `DB_CPUS`/`K6_CPUS`: зменш значення в `.env` або додай CPU у Settings → Resources |

### Корисні команди

```bash
docker compose logs -f lb                       # HAProxy: кожен запит з backend/вузлом і часом
docker compose logs -f api-1 api-2              # логи інстансів
docker compose exec db psql -U watchtrack       # консоль БД (primary)
docker compose exec db-replica psql -U watchtrack   # консоль репліки (ЛР6, лише читання)
docker compose exec redis redis-cli -a watchtrack --no-auth-warning   # консоль Redis (сесії)
docker compose exec cache redis-cli -a watchtrack --no-auth-warning --scan --pattern "wt:v1:*"   # ключі кешу (ЛР4)
docker compose exec cache redis-cli -a watchtrack --no-auth-warning monitor   # кожна команда до кешу наживо
docker compose down -v && docker compose up --build -d                # чистий старт з нуля
```

### Запуск без Docker (для розробки)

```bash
python -m venv .venv
source .venv/bin/activate                       # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
docker compose -f docker-compose.yml -f docker-compose.debug.yml up -d db redis cache   # сховища з портами на хості
# Mac/Linux:
export DATABASE_URL=postgresql+asyncpg://watchtrack:watchtrack@localhost:5433/watchtrack
export REDIS_URL=redis://:watchtrack@localhost:6380/0
export CACHE_URL=redis://:watchtrack@localhost:6381/0
# Windows PowerShell:
#   $env:DATABASE_URL="postgresql+asyncpg://watchtrack:watchtrack@localhost:5433/watchtrack"
#   $env:REDIS_URL="redis://:watchtrack@localhost:6380/0"
#   $env:CACHE_URL="redis://:watchtrack@localhost:6381/0"
alembic upgrade head && python -m scripts.seed
uvicorn app.main:app --reload
ruff check . && ruff format --check .           # перевірка стилю коду
```

---

## 2. Доменний аналіз

### Сутності

| Сутність | Таблиця | Опис | Ключові поля |
|---|---|---|---|
| **User** | `users` | Користувач сервісу | `username` (унікальний), `email` (унікальний), `password_hash` (scrypt, ЛР2) |
| **Title** | `titles` | Фільм або серіал | `type` (movie/series), `name`, `year`, `runtime_minutes`, `genres[]` |
| **Season** | `seasons` | Сезон серіалу | `title_id`, `number` (0 — спецвипуски) |
| **Episode** | `episodes` | Серія сезону | `season_id`, `number`, `air_date`, `runtime_minutes` |
| **UserTitle** | `user_titles` | Тайтл у списку користувача | PK (`user_id`, `title_id`), `status`, `rating` 1–10 |
| **EpisodeWatch** | `episode_watches` | Факт перегляду серії | PK (`user_id`, `episode_id`), `watched_at` |

### ER-діаграма

```mermaid
erDiagram
    USERS ||--o{ USER_TITLES : "веде список"
    TITLES ||--o{ USER_TITLES : "є у списках"
    TITLES ||--o{ SEASONS : "має"
    SEASONS ||--o{ EPISODES : "містить"
    USERS ||--o{ EPISODE_WATCHES : "переглянув"
    EPISODES ||--o{ EPISODE_WATCHES : "переглянута"

    USERS {
        int id PK
        varchar username UK
        varchar email UK
        varchar display_name
        varchar password_hash "scrypt, ЛР2"
        timestamptz created_at
    }
    TITLES {
        int id PK
        enum type "movie | series"
        varchar name
        varchar original_name
        smallint year
        text description
        smallint runtime_minutes
        varchar_array genres "GIN-індекс"
    }
    SEASONS {
        int id PK
        int title_id FK
        smallint number "UNIQUE(title_id, number)"
        date release_date
    }
    EPISODES {
        int id PK
        int season_id FK
        smallint number "UNIQUE(season_id, number)"
        date air_date
        smallint runtime_minutes
    }
    USER_TITLES {
        int user_id PK,FK
        int title_id PK,FK
        enum status "planned | watching | completed | dropped"
        smallint rating "CHECK 1..10"
        timestamptz updated_at
    }
    EPISODE_WATCHES {
        int user_id PK,FK
        int episode_id PK,FK
        timestamptz watched_at
    }
```

### Бізнес-правила

1. **Автоматичний статус.** Перша відмічена серія переводить тайтл у `watching` (і додає його у список, якщо його там не було). Відмітка останньої серії дає `completed`. Зняття відмітки з завершеного серіалу повертає `watching`.
2. **Ідемпотентність відміток.** Повторна відмітка серії нічого не дублює: складений PK + `INSERT ... ON CONFLICT DO NOTHING`. Відповідь `201`, якщо серію відмічено вперше, і `200`, якщо вона вже була відмічена.
3. **Оцінку не можна поставити тайтлу зі статусом `planned`**: не можна оцінити те, що ще не дивився.
4. **Сезони є тільки в серіалів.** Фільму не можна додати сезон.
5. **Унікальність:** номер сезону в межах серіалу та номер серії в межах сезону.
6. **Каскадне видалення.** Видалення тайтлу прибирає його сезони, серії, відмітки й записи у списках (`ON DELETE CASCADE` на рівні БД).
7. **Узгодженість під конкурентним доступом.** Зміни прогресу одного користувача по одному тайтлу серіалізуються транзакційним advisory-lock. Без нього дві паралельні відмітки двох останніх серій не виставили б `completed` (аномалія write skew). Блокування живе в PostgreSQL, тому працює і між різними інстансами API (ЛР2).
8. **Захист входу (ЛР2).** Після 5 невдалих спроб входу username блокується на 15 хвилин — спільно для всіх інстансів.

---

## 3. Специфікація API

Повна інтерактивна специфікація: **Swagger UI** за адресою http://localhost:8000/docs. Щоб викликати захищені ендпоінти зі Swagger, натисни **Authorize** і встав токен з `POST /auth/login`. Усі бізнес-ендпоінти мають префікс `/api/v1`. Кожна відповідь містить заголовки `X-Instance-ID` (який інстанс обробив запит), `X-Worker-PID`, `X-Process-Time-Ms`, а від балансувальника — `X-LB-Backend` (активний алгоритм), `X-LB-Server` і `X-Request-ID`. Кешовані ендпоінти (ЛР4, позначені 🗄) додають `X-Cache: HIT | MISS | BYPASS` і `X-Cache-Key`. ЛР6: відповіді, що звертались до БД, містять `X-DB-Node: primary | replica` і `X-DB-Route` (клас консистентності або причина fallback, розділ 11.3).

### Каталог

| Метод | Шлях | Опис | Коди |
|---|---|---|---|
| `POST` | `/titles` | Додати фільм/серіал разом із сезонами та серіями | 201, 422 |
| `GET` | `/titles` 🗄 | Каталог: фільтри `type`, `genre`, `year`, пошук `q`, сортування `sort`, пагінація `limit`/`offset` | 200, 422 |
| `GET` | `/titles/{id}` 🗄 | Сторінка тайтлу: сезони, середня оцінка, кількість глядачів | 200, 404 |
| `PATCH` | `/titles/{id}` | Часткове оновлення | 200, 404, 422 |
| `DELETE` | `/titles/{id}` | Видалення (каскадно) | 204, 404 |
| `POST` | `/titles/{id}/seasons` | Додати сезон | 201, 404, 409, 422 |
| `GET` | `/titles/{id}/seasons/{n}` 🗄 | Сезон зі списком серій | 200, 404 |
| `POST` | `/titles/{id}/seasons/{n}/episodes` | Вийшла нова серія | 201, 404, 409 |
| `GET` | `/trending` 🗄 | Популярне за N днів (`days`, `limit`, `type`). Спільний кеш у Redis, заголовок `X-Cache: HIT/MISS/BYPASS` | 200 |

### Автентифікація: сесії в Redis (ЛР2)

| Метод | Шлях | Опис | Коди |
|---|---|---|---|
| `POST` | `/users` | Реєстрація (`username`, `email`, `password` ≥ 8 символів) | 201, 409, 422 |
| `POST` | `/auth/login` | Вхід: створює сесію в Redis і повертає `access_token` | 200, 401, 429 |
| `POST` | `/auth/logout` | Вихід: видаляє сесію (діє на всіх інстансах) | 204, 401 |
| `GET` | `/auth/me` | Поточний користувач, хто видав сесію (`created_by`), хто обробив запит (`served_by`) | 200, 401 |

### Трекінг поточного користувача (заголовок `Authorization: Bearer <token>`)

| Метод | Шлях | Опис | Коди |
|---|---|---|---|
| `GET` | `/me/titles` | Мої списки (`status`, пагінація) | 200, 401 |
| `PUT` | `/me/titles/{title_id}` | Встановити статус і оцінку (upsert) | 201 / 200, 401, 404, 422 |
| `DELETE` | `/me/titles/{title_id}` | Прибрати зі списку разом із відмітками | 204, 401, 404 |
| `GET` | `/me/titles/{title_id}/progress` | Прогрес і наступна серія | 200, 401, 404 |
| `POST` | `/me/episodes/{episode_id}/watch` | Відмітити серію (ідемпотентно) | 201 / 200, 401, 404 |
| `DELETE` | `/me/episodes/{episode_id}/watch` | Зняти відмітку | 200, 401, 404 |
| `POST` | `/me/seasons/{season_id}/watch` | Відмітити весь сезон | 201 / 200, 401, 404 |
| `GET` | `/me/stats` | Моя статистика | 200, 401 |

### Ендпоінти ЛР1 за `user_id` у шляху

`GET /users/{id}`, `GET /users/{id}/stats`, а також `/users/{id}/titles…`, `/users/{id}/episodes…` і `/users/{id}/seasons…` повторюють `/me/…`. Вони залишені для сумісності з демонстрацією ЛР1 і будуть закриті авторизацією в лабораторній з безпеки.

Службові ендпоінти:
- `GET /health` — **readiness** для балансувальника: інстанс, PID, стан primary і репліки, режим (`read-write` / `read-only`), Redis і кеш. `200` — «приймай трафік» (`ok`, `degraded` без репліки, `read-only` без primary), `503` — недоступні **обидва** вузли БД, «виключи з пулу».
- `GET /health/live` — **liveness** для Docker: процес живий, залежності не перевіряються.
- `GET /api/v1/lab/work?cpu_ms=&io_ms=&slow_instance=&slow_ms=` — синтетичне навантаження для експериментів ЛР3 (вмикається `ENABLE_LAB_ENDPOINTS=true`).
- `GET /api/v1/lab/env`, `GET /api/v1/lab/db-stats` — ЛР5: специфікація середовища (ліміти контейнера, пул, параметри PostgreSQL, кеш) і знімок навантаження на БД (транзакції, активні запити, очікування на lock, зайнятість пулу); k6 опитує їх під час тесту.
- `GET /api/v1/lab/replication` — ЛР6: LSN primary, стан і відставання репліки (`pg_stat_replication`), LSN отримання/відтворення на репліці; `PUT /api/v1/lab/replication/delay?ms=3000` — штучна затримка застосування WAL на репліці для демонстрації stale read (`ms=0` вимикає).
- `GET /api/v1/lab/cache/stats` — ЛР4: HIT/MISS/інвалідації з усіх інстансів, стан Redis-кешу; `DELETE /api/v1/lab/cache` — очистити кеш (холодний старт); `DELETE /api/v1/lab/cache/metrics` — обнулити лічильники. Заголовок запиту `X-Cache-Bypass: 1` змушує прочитати з БД в обхід кешу (для порівняння). Усе це лише при `ENABLE_LAB_ENDPOINTS=true`.

### Формат помилок

Усі помилки мають однакову структуру:

```json
{ "error": { "code": "not_found", "message": "Title 999 not found" } }
```

| HTTP | `code` | Коли |
|---|---|---|
| 401 | `unauthorized` | Немає токена, або сесія завершилась чи видалена |
| 404 | `not_found` | Ресурсу не існує |
| 409 | `conflict` | Дублікат (username, номер сезону/серії) |
| 422 | `validation_error` | Невалідне тіло чи параметри (поле `details` з переліком помилок) |
| 422 | `business_rule_violation` | Порушення бізнес-правила (оцінка для `planned`, сезон для фільму) |
| 429 | `too_many_requests` | 5 невдалих входів поспіль (блокування на 15 хв, заголовок `Retry-After`) |
| 503 | `state_store_unavailable` | Redis недоступний (сесії), каталог при цьому працює |
| 503 | `read_only_mode` | ЛР6: primary недоступний — записи тимчасово неможливі, читання працюють з репліки (`Retry-After: 5`) |
| 503 | `database_unavailable` | ЛР6: потрібного вузла БД немає (strong-операція без primary або обидва вузли недоступні) |
| 500 | `internal_error` | Непередбачена помилка (деталі тільки в логах сервера) |

### Приклади запитів

Найзручніше виконувати їх у **Swagger** (http://localhost:8000/docs) або **Postman** (`docs/postman/`). Для терміналу нижче наведено cURL: на Mac команда `curl`, у Windows PowerShell — `curl.exe`. Приклади з передачею JSON для обох систем є в [розділі 7.5](#75-моделювання-збоїв-та-тестування-консистентності).

```bash
# Каталог: серіали жанру drama, новіші спершу
curl "http://localhost:8000/api/v1/titles?type=series&genre=drama&sort=-year"

# Сторінка серіалу «Пуститися берега»
curl http://localhost:8000/api/v1/titles/1

# Тренди: повтор запиту протягом 60 с дає X-Cache: HIT, навіть з іншого інстансу
curl -i "http://localhost:8000/api/v1/trending?days=7&limit=5"

# Сторінка тайтлу: перший запит X-Cache: MISS (з БД), повторний — HIT (з Redis-кешу, ЛР4)
curl -s -o /dev/null -D - http://localhost:8000/api/v1/titles/1 | grep -i x-cache
```

---

## 4. Піковий сценарій навантаження (High-Load Scenario)

### «Ніч прем'єри»

О 04:00 виходить нова серія популярного серіалу. Протягом першої години сотні тисяч людей дивляться її й заходять на сайт. Послідовність запитів одного користувача:

```
1. GET  /api/v1/titles/{id}                       — оновлює сторінку серіалу, чекає на нову серію
2. GET  /api/v1/titles/{id}/seasons/{n}           — відкриває сезон
3. POST /api/v1/users/{u}/episodes/{e}/watch      — відмічає серію переглянутою   ← найважча операція
4. GET  /api/v1/users/{u}/titles/{id}/progress    — дивиться прогрес
5. GET  /api/v1/trending?days=1                   — головна з трендами
```

**Оцінка навантаження:** 300 000 глядачів, з них половина відмічає серію в перші 15 хвилин.
- Запис: 150 000 / 900 с ≈ **170 відміток/с** у середньому, на піку (перші хвилини) ×5 ≈ **850/с**.
- Одна відмітка — це одна транзакція з ~8 SQL-запитами (перевірка користувача й серії, блокування, INSERT, два COUNT, оновлення статусу, пошук наступної серії). Разом ≈ **6 800 SQL-запитів/с** тільки на запис.
- Читання (кроки 1, 2, 4, 5) ≈ у 10 разів більше за запис: **~8 000 HTTP-запитів/с**, і всі вони б'ють в один і той самий тайтл.

**Чому це найресурсоємніша операція:** пікові записи в найбільшу таблицю (`episode_watches`) з fsync WAL на кожен commit. Кожен запит утримує з'єднання з пулу всю транзакцію, а паралельно йдуть важкі агрегати на читання (рейтинг тайтлу, тренди) по тих самих даних.

---

## 5. Архітектура

### Архітектурний стиль: модульний моноліт, розгорнутий як N stateless-інстансів

Код — один сервіс із чітко розділеними шарами та модулями:

- **Шари:** `routers` (HTTP, валідація, автентифікація) → `services` (бізнес-логіка, транзакції) → `models` (ORM, персистентність).
- **Модулі домену:** каталог (`titles`), трекінг (`tracking`), аналітика (`stats`), користувачі (`users`), сесії (`auth`, `sessions`).

Розгортається цей сервіс як **пул взаємозамінних інстансів** за балансувальником (ЛР2–ЛР3). Увесь стан, що переживає запит, живе у двох централізованих сховищах:

| Сховище | Що зберігає | Консистентність |
|---|---|---|
| **PostgreSQL** | бізнес-дані: користувачі, каталог, списки, відмітки | строга (ACID-транзакції) |
| **Redis** (`wt-redis`) | сесії, лічильники невдалих входів | атомарні команди |
| **Redis-кеш** (`wt-cache`, ЛР4) | *копії* відповідей: сторінки тайтлів, сезони, каталог, тренди | тайтли/сезони/каталог — явна інвалідація при записі (+ TTL); тренди — eventual (TTL 60 с) |

**Чому модульний моноліт, а не мікросервіси одразу:**
- для одного розробника це найменші накладні витрати на розгортання і налагодження;
- одна БД дає справжні транзакції та FK-цілісність там, де вони критичні (відмітка + статус);
- межі модулів уже проведені, тож у наступних роботах аналітику й обробку відміток можна винести в окремі воркери через чергу без переписування решти.

**Рішення, закладені під масштабування:**
- **Stateless-інстанси** (ЛР2): жодного бізнес-стану в пам'яті процесу, тому інстанси можна додавати й прибирати будь-коли.
- **Асинхронний I/O** (FastAPI + asyncpg + redis.asyncio): один процес обслуговує сотні одночасних запитів, поки ті чекають на БД.
- **Пули з'єднань** з `pool_pre_ping`: автоматичне перепідключення після рестарту БД.
- **`lazy="raise"` на всіх зв'язках ORM**: неявне довантаження (джерело N+1) неможливе, кожен зв'язок завантажується явно (`selectinload`).
- **Індекси під реальні запити**, зокрема GIN на `genres` для фільтра `genres @> ARRAY[...]`.
- **Ідемпотентні операції запису**: клієнт і балансувальник можуть безпечно повторити запит після збою.
- **Розподілений кеш** (ЛР4): гарячі читання (сторінка тайтлу, тренди, каталог) не доходять до PostgreSQL, а сам кеш — необов'язкова залежність (graceful degradation).

### Діаграма контейнерів (C4, рівень Container)

Суцільні лінії — реалізовано (ЛР1–ЛР4). Пунктир — заплановано в наступних роботах. Усі схеми також збережені як PNG у папці `docs/` (для звіту).

```mermaid
flowchart TB
    user(["👤 Користувач<br/>[Person]"])

    subgraph system ["WatchTrack [Software System]"]
        lb["<b>Load Balancer</b><br/>[Container: HAProxy 2.8]<br/>RR / LeastConn / Weighted / IP Hash,<br/>active + passive health checks"]
        api1["<b>api-1</b><br/>[Container: Python, FastAPI]<br/>stateless"]
        api2["<b>api-2</b><br/>[Container: Python, FastAPI]<br/>stateless"]
        api3["<b>api-3</b><br/>[Container: Python, FastAPI]<br/>stateless"]
        db[("<b>Database</b><br/>[Container: PostgreSQL 16]<br/>бізнес-дані")]
        redis[("<b>State Store</b><br/>[Container: Redis 7, AOF]<br/>сесії, лічильники")]
        cache[("<b>Distributed Cache</b><br/>[Container: Redis 7, ЛР4]<br/>allkeys-lfu, без persistence")]
        migr["<b>migrate</b> [одноразова задача]<br/>Alembic + демо-дані,<br/>виконується один раз до старту API"]

        mq[["Message Broker<br/>[RabbitMQ]"]]:::planned
        worker["Workers<br/>агрегати, сповіщення"]:::planned
    end

    tmdb["TMDB API<br/>[External System]"]:::planned

    user -- "HTTP :8000" --> lb
    lb -- "HTTP" --> api1
    lb -- "HTTP" --> api2
    lb -- "HTTP" --> api3
    api1 & api2 & api3 -- "SQL/TCP 5432" --> db
    api1 & api2 & api3 -- "RESP/TCP 6379" --> redis
    api1 & api2 & api3 -- "Cache-Aside" --> cache
    migr -- "DDL" --> db

    api1 -.->|"AMQP"| mq
    mq -.-> worker -.-> db
    worker -.->|"HTTPS"| tmdb

    classDef planned stroke-dasharray: 5 5,opacity:0.6
```

### Діаграма компонентів інстансу API (C4, рівень Component)

Усі інстанси однакові. Схема взаємодії кількох інстансів зі сховищами наведена в [розділі 7.6](#76-оновлена-архітектура-c4-component-кілька-stateless-інстансів).

```mermaid
flowchart TB
    client(["HAProxy"])

    subgraph api ["API instance (FastAPI) — однаковий для api-1, api-2, api-3, …"]
        mw["Middleware<br/>X-Instance-ID, X-Worker-PID, X-Process-Time-Ms"]

        subgraph routers ["Routers — HTTP-шар"]
            direction LR
            r_auth["auth<br/>login / logout / me"] ~~~ r_me["me<br/>трекінг через сесію"] ~~~ r_titles["titles<br/>каталог, тренди"] ~~~ r_users["users / tracking<br/>(ЛР1)"] ~~~ r_health["health<br/>live / ready"] ~~~ r_lab["lab<br/>(ЛР3)"]
        end

        dep["Auth dependency<br/>Bearer → сесія з Redis<br/>на КОЖЕН запит"]

        subgraph services ["Services — бізнес-логіка"]
            direction LR
            s_auth["auth<br/>вхід, ліміт спроб"] ~~~ s_sessions["sessions<br/>сховище сесій"] ~~~ s_tracking["tracking<br/>статуси, advisory-lock<br/>+ інвалідація"] ~~~ s_titles["titles<br/>кеш + інвалідація"] ~~~ s_stats["stats<br/>тренди + кеш"]
        end

        orm["SQLAlchemy ORM<br/>+ пул з'єднань"]
        rc["redis.asyncio<br/>+ пул з'єднань"]
        cc["CacheClient (ЛР4)<br/>Cache-Aside · lock · circuit breaker"]
    end

    db[("PostgreSQL")]
    redis[("Redis")]
    cache[("Redis-кеш")]

    client --> mw --> routers
    routers --> dep
    routers --> services
    services --> orm -- "asyncpg" --> db
    services --> rc --> redis
    services --> cc --> cache
    dep --> rc
```

### Потік даних «відмітити серію» (sequence, ЛР1)

Варіант зі сесією, що проходить через балансувальник і Redis, наведено в [розділі 7.3](#73-stateless-request-flow-відмітити-серію).

```mermaid
sequenceDiagram
    autonumber
    participant C as Клієнт
    participant R as Router (tracking)
    participant S as TrackingService
    participant DB as PostgreSQL

    C->>R: POST /users/1/episodes/21/watch
    R->>S: mark_episode(user=1, episode=21)
    S->>DB: SELECT user / title_id серії
    S->>DB: pg_advisory_xact_lock(user, title)
    S->>DB: INSERT episode_watches ... ON CONFLICT DO NOTHING RETURNING
    S->>DB: COUNT серій тайтлу / COUNT переглянутих
    S->>DB: UPSERT/UPDATE user_titles.status
    S->>DB: SELECT наступна непереглянута серія
    S->>DB: COMMIT (знімає блокування)
    S-->>R: WatchResult {episodes_marked, progress}
    R-->>C: 201 Created (або 200, якщо вже було відмічено)
```

---

## 6. Аналіз вузьких місць (Bottleneck Analysis)

Аналіз теоретичний, на основі спроєктованої архітектури та планів виконання запитів. Перевірка навантажувальними тестами та усунення вузьких місць — у наступних лабораторних.

### BN-1. Тренди: `GET /api/v1/trending`

| | |
|---|---|
| **Компонент / запит** | `stats.get_trending`: `UNION ALL` по `episode_watches` (JOIN `episodes` → `seasons`) і `user_titles` за N днів, потім `COUNT(DISTINCT user_id) GROUP BY title_id ORDER BY ... LIMIT` |
| **Root cause** | **CPU-bound агрегація + I/O.** Запит щоразу перераховує сирі події за весь період: при 100 000 відміток/год за 7 днів це ~17 млн рядків для JOIN, хеш-агрегації й сортування. Результат однаковий для всіх користувачів, але обчислюється заново на кожен запит. `COUNT(DISTINCT)` вимагає сортування або хеша в пам'яті, і при нестачі `work_mem` сортування йде на диск. |
| **Симптоматика** | Latency росте лінійно з обсягом подій у вікні: від мілісекунд на демо-даних до секунд на продакшн-обсязі. **p99 різко зростає** саме під час прем'єри, коли подій найбільше. CPU БД близько 100% і сповільнює *всі* інші запити. З'єднання утримуються довго, тож можливе **вичерпання пулу** (`QueuePool limit reached`). RPS ендпоінту впирається в одиниці-десятки запитів/с. |

### BN-2. Відмітка серії в «ніч прем'єри»: `POST /users/{id}/episodes/{id}/watch`

| | |
|---|---|
| **Компонент / запит** | `tracking.mark_episode`: транзакція з ~8 запитів, INSERT у `episode_watches` |
| **Root cause** | **Connection pool exhaustion + I/O wait на WAL.** Кожен запит займає з'єднання з пулу (`pool_size=10 + max_overflow=10` на воркер) на весь час транзакції з 8 мережевими round-trip до БД. При 850 запитах/с і ~15 мс на транзакцію потрібно ~13 з'єднань *постійно*, а на піках більше. До того ж PostgreSQL за замовчуванням має `max_connections=100`, що обмежує сумарну кількість воркерів × пул. Кожен COMMIT робить fsync WAL на диск. Індекс `ix_episode_watches_watched_at` монотонно зростає, тож вставки б'ють в одну «праву» сторінку B-tree (**hot page / lock contention на рівні буфера**). Advisory-lock коректно серіалізує дії *одного* користувача, але додає ще один round-trip. |
| **Симптоматика** | Ріст **p95/p99 latency** через очікування вільного з'єднання (до `pool_timeout=30s`), далі **HTTP 500** з `TimeoutError` пулу. Ріст **I/O wait** і `WALWrite` в `pg_stat_activity`. **Throughput (RPS) виходить на плато** і не росте зі збільшенням кількості клієнтів, а частка помилок росте. |

### BN-3. Сторінка популярного тайтлу: `GET /api/v1/titles/{id}`

| | |
|---|---|
| **Компонент / запит** | `titles.get_title_details`: 3 SQL-запити, включно з `AVG(rating)`, `COUNT(rating)`, `COUNT(*) FILTER (...)` по `user_titles WHERE title_id = ?` |
| **Root cause** | **Read amplification, повторне обчислення незмінних даних.** Агрегати рахуються на кожен запит. Для популярного серіалу з 500 000 записів у `user_titles` це index scan по пів мільйона рядків *на кожен перегляд сторінки*. Під час прем'єри тисячі людей одночасно оновлюють *одну й ту саму* сторінку й отримують ідентичний результат. Кешу немає. |
| **Симптоматика** | Latency сторінки **пропорційна популярності тайтлу**: найпопулярніші сторінки найповільніші. Високий CPU і `shared_buffers` hit на одних і тих самих блоках. Знижений **throughput** читання, що конкурує з BN-2 за з'єднання пулу. |

### BN-4. Пошук і пагінація каталогу: `GET /api/v1/titles?q=...&offset=...`

| | |
|---|---|
| **Компонент / запит** | `titles.list_titles`: `name ILIKE '%q%' OR original_name ILIKE '%q%'`, плюс окремий `COUNT(*)` і `OFFSET` |
| **Root cause** | **Відсутність придатного індексу.** Шаблон з `%` на початку не може використати B-tree індекс `ix_titles_name`, тож `EXPLAIN` показує **Seq Scan** по всій таблиці `titles`. Запит виконується двічі (дані + `COUNT(*)` для `total`). `OFFSET N` змушує БД прочитати й відкинути N рядків, тож глибокі сторінки повільніші за перші. |
| **Симптоматика** | Latency пошуку **росте лінійно з розміром каталогу** (сотні тисяч тайтлів після імпорту з TMDB — сотні мс). Ріст CPU. Аномально повільні глибокі сторінки (`offset=5000`). Пошук «на кожне натискання клавіші» множить навантаження. |

### BN-5. Статистика активного користувача: `GET /api/v1/users/{id}/stats`

| | |
|---|---|
| **Компонент / запит** | `stats.get_user_stats`: JOIN `episode_watches → episodes → seasons → titles` по всіх переглядах користувача + ще 3 агрегати |
| **Root cause** | **Обчислення на льоту без денормалізації.** У «важкого» користувача (10 000+ переглянутих серій) кожен виклик перебирає всю його історію з трьома JOIN. Дані змінюються рідко, а читаються часто (сторінка профілю). |
| **Симптоматика** | Висока **дисперсія latency між користувачами**: p50 у нормі, а **p99 визначається найактивнішими користувачами**. Додатковий I/O на холодних даних (історія, якої немає в кеші сторінок БД). |

### Підсумок і план усунення

| # | Вузьке місце | Тип обмеження | Напрям усунення (наступні ЛР) |
|---|---|---|---|
| BN-1 | Тренди | CPU, I/O | ✅ ЛР2: спільний кеш у Redis з TTL 60 с. ✅ ЛР4: окремий Redis-кеш, захист від stampede (cold 81 мс → hot 1.5 мс). Далі: лічильники в Redis (sorted set по днях) |
| BN-2 | Відмітка серії | Connection pool, WAL I/O | Черга подій (RabbitMQ), батч-вставки, PgBouncer, менше round-trip |
| BN-3 | Сторінка тайтлу | Read amplification | ✅ ЛР4: Cache-Aside у Redis + інвалідація при записі (×34 cold→hot, ×17.7 RPS). Далі: денормалізовані лічильники |
| BN-4 | Пошук | Seq Scan | Частково ЛР4: кеш популярних сторінок каталогу (ключ = хеш параметрів). Далі: `pg_trgm` + GIN або OpenSearch, keyset-пагінація |
| BN-5 | Статистика | Обчислення на льоту | Інкрементальні агрегати, оновлювані воркером |

Спільна архітектурна точка відмови: **один інстанс PostgreSQL** (SPOF, немає реплік для читання). Розв'язується реплікацією в наступних роботах. Єдиний інстанс API як точку відмови усунено в ЛР2: тепер їх два за балансувальником.

---

## 7. ЛР2: Stateless-архітектура

> **Примітка після ЛР3.** У ЛР2 балансувальником був Nginx, а репліки мали прямі порти 8001/8002. У ЛР3 Nginx замінено на HAProxy, а прямі порти закрито (інкапсуляція). Скрипти `tester` працюють як і раніше, бо звертаються до реплік у внутрішній мережі. Для Postman і cURL з прямими портами запускай стек у debug-режимі: `docker compose -f docker-compose.yml -f docker-compose.debug.yml up -d`.

**Мета:** будь-який інстанс API обробляє будь-який запит. Падіння чи перезапуск інстансу не втрачає бізнес-стан, і для цього не потрібні sticky sessions.

### 7.1. Аудит та класифікація стану

#### Класифікація

| Категорія | Що саме | Де в коді | Чому так |
|---|---|---|---|
| **1. Ephemeral / Local Safe** (може жити в процесі) | Пул з'єднань PostgreSQL | `app/database.py` → `engine` | Інфраструктура процесу без бізнес-даних, після рестарту створюється заново |
| | Пул з'єднань Redis | `app/redis_client.py` → `redis` | Те саме |
| | Конфігурація | `app/config.py` → `get_settings()` (`@lru_cache`, `frozen=True`) | Незмінна, береться з env і однакова для всіх інстансів |
| | Константи | `ERR_*`, `NAMING_CONVENTION`, `_SORTS` (`Final`, `MappingProxyType`) | Лише читання, змінити під час запиту неможливо |
| | Об'єкти запиту | `AsyncSession`, `AuthContext`, Pydantic-моделі | Живуть один запит, після відповіді зникають |
| | Діагностика | логи (stdout), `X-Process-Time-Ms`, `X-Worker-PID` | Локальні за природою, на бізнес-логіку не впливають |
| **2. Shared / Externalized** (спільний для всіх інстансів) | Користувачі, каталог, списки, відмітки | PostgreSQL | ACID-транзакції, строга консистентність |
| | **Сесії** | Redis `session:<sha256(token)>`, TTL 24 год (ковзний) | Вхід через api-1 працює на api-2; logout діє всюди |
| | **Кеш трендів** | Redis `cache:trending:v1:<days>:<limit>:<type>`, TTL 60 с (з ЛР4 — окремий Redis-кеш, ключ `wt:v1:stats:trending:…`, розділ 9.4) | Одна версія кешу на всю систему |
| | **Лічильник невдалих входів** | Redis `login_fail:<username>`, `INCR` + `EXPIRE` 15 хв | Ліміт 5 спроб — на всю систему, а не на інстанс |
| | **Розподілені блокування** | PostgreSQL `pg_advisory_xact_lock` | Прогрес користувача, міграції, сід — серіалізуються між контейнерами |
| | Версія схеми БД | таблиця `alembic_version` | Міграції застосовуються один раз |
| **3. Critical Stateful** (підлягає вилученню) | Див. таблицю усунених залежностей нижче | — | Після рефакторингу: **0 знайдено** |

#### Автоматичний аудит коду

`scripts/state_audit.py` розбирає код `app/` через AST і шукає конструкції, що тримають стан у пам'яті процесу:
- змінювані `dict`/`list`/`set` на рівні модуля;
- `global` / `nonlocal`;
- `threading`/`asyncio.Lock`;
- змінювані атрибути класів;
- `@lru_cache` на функціях з аргументами (локальний кеш даних);
- запис у локальні файли.

```bash
docker compose run --rm tester scripts.state_audit
```

**До рефакторингу** аудит знайшов 6 змінюваних словників на рівні модулів. Фактично це були константи, але нічого не заважало коду змінити їх під час запиту й отримати розбіжність між інстансами:

```
✘ CRITICAL  app/database.py:12        NAMING_CONVENTION = <змінюваний контейнер>
✘ CRITICAL  app/routers/common.py:20  ERR_404 = <змінюваний контейнер>
✘ CRITICAL  app/routers/common.py:21  ERR_409 = <змінюваний контейнер>
✘ CRITICAL  app/routers/common.py:22  ERR_422 = <змінюваний контейнер>
✘ CRITICAL  app/routers/common.py:23  ERR_401 = <змінюваний контейнер>
✘ CRITICAL  app/services/titles.py:23 _SORTS = <змінюваний контейнер>
CRITICAL: 6   SAFE: 5
```

**Після рефакторингу** всі 6 позначені `Final`, а `_SORTS` став `MappingProxyType`, тобто незмінним навіть під час виконання:

```
✔ SAFE  app/config.py:38          @lru_cache get_settings()  один незмінний об'єкт конфігурації на процес
✔ SAFE  app/database.py:31        engine                     пул з'єднань PostgreSQL
✔ SAFE  app/redis_client.py:14    redis                      пул з'єднань Redis
✔ SAFE  app/services/titles.py:25 _SORTS: Final              константа лише для читання
...
CRITICAL: 0   SAFE (зафіксовано й обґрунтовано): 11
Прихованого стану в пам'яті процесу не знайдено.
```

Скрипт повертає код 1, якщо знаходить CRITICAL, тож його можна вбудувати в CI.

#### Перелік усунених in-memory залежностей

| # | Залежність | Ризик при кількох інстансах | Як усунено |
|---|---|---|---|
| 1 | **Міграції й сід на старті кожного контейнера API** (entrypoint ЛР1) | Паралельний старт двох інстансів → дві одночасні міграції. Сід «перевір, чи каталог порожній, і заповни» (check-then-act) міг виконатися двічі | Окрема одноразова задача `migrate` у compose (`service_completed_successfully`). Як захист — advisory-lock у `alembic/env.py` і `scripts/seed.py` |
| 2 | **Ідентичність користувача лише в URL** (ЛР1: `/users/{id}/…`, сесій не було) | Наївне додавання сесій — `SESSIONS: dict` у пам'яті або sticky sessions на балансувальнику | Сесії одразу в Redis: `/auth/login` → токен, `/me/…` читає сесію з Redis на кожен запит |
| 3 | **Кеш трендів** (BN-1: важкий агрегат) | `@lru_cache` чи `dict` з TTL у процесі → N різних версій трендів, N× навантаження на БД, «стрибки» даних між запитами | Спільний cache-aside у Redis з TTL, заголовок `X-Cache` |
| 4 | **Лічильник невдалих входів** | Лічильник у пам'яті дає N×5 спроб при N інстансах. Перезапуск обнуляє блокування | Redis `INCR` + `EXPIRE NX` (атомарно, спільно) |
| 5 | **Блокування прогресу** | `asyncio.Lock` серіалізує лише в межах одного процесу | `pg_advisory_xact_lock(user, title)` у PostgreSQL (з ЛР1, перевірено при 2 інстансах) |
| 6 | **6 змінюваних модульних словників** | Мутація під час запиту → розбіжність стану між інстансами | `Final` / `MappingProxyType`, перевіряється аудитом |
| 7 | **Один контейнер `api` з фіксованим портом** | Немає горизонтального масштабування й failover | 2 інстанси за Nginx, кожен має ідентифікатор |

### 7.2. Рефакторинг: що змінено в коді

| Файл | Зміна |
|---|---|
| `app/redis_client.py` | Клієнт Redis (пул з'єднань на процес) |
| `app/services/sessions.py` | Сховище сесій: `SET … EX`, `GETEX … EX` (читання + продовження TTL атомарно), `DEL` |
| `app/services/auth.py` | Вхід зі scrypt-хешем пароля і спільним лічильником невдалих спроб |
| `app/routers/common.py` | Залежність `Auth`: `Authorization: Bearer` → сесія з Redis **на кожен запит** |
| `app/routers/auth.py`, `app/routers/me.py` | `/auth/*` і `/me/*` — ідентичність з сесії, а не з URL чи пам'яті |
| `app/services/stats.py` | Тренди через спільний кеш у Redis, деградація до БД, якщо Redis недоступний |
| `app/main.py` | Заголовки `X-Instance-ID`, `X-Worker-PID`; ID інстансу в кожному рядку логу |
| `app/routers/health.py` | `/health` показує інстанс, PID, стан БД і Redis |
| `alembic/versions/0002_…` | `users.password_hash` |
| `alembic/env.py`, `scripts/seed.py` | Розподілені блокування на час міграцій і сіду |
| `docker/entrypoint.sh` | Режими `migrate` (один раз) і `api` (скільки завгодно копій) |
| `docker-compose.yml`, `docker/nginx/` (з ЛР3 замінено на `docker/haproxy/`) | Redis, migrate, api-1, api-2, балансувальник |

### 7.3. Stateless Request Flow: «відмітити серію»

**Запит:** `POST /api/v1/me/episodes/{episode_id}/watch` з заголовком `Authorization: Bearer <token>`.

| Етап | Що відбувається | Де стан |
|---|---|---|
| **1. Вхідні параметри** | `episode_id` у шляху + **context token** у заголовку. Більше нічого: ні cookie прив'язки до вузла, ні ID інстансу | Клієнт |
| **2. Вичитування контексту** | `GETEX session:<sha256(token)> EX 86400` — одна атомарна команда повертає `user_id` і продовжує сесію. Потім `SELECT` користувача й `title_id` серії | Redis, PostgreSQL |
| **3. Атомарні зміни** | Одна транзакція PostgreSQL: `pg_advisory_xact_lock(user, title)` → `INSERT … ON CONFLICT DO NOTHING` → перерахунок прогресу → оновлення статусу → `COMMIT`. Або все, або нічого: якщо процес упаде до `COMMIT`, PostgreSQL відкотить транзакцію | PostgreSQL |
| **4. Після відповіді** | `AuthContext` і ORM-об'єкти зникають, з'єднання повертаються в пул. **У пам'яті процесу не лишається нічого**, тож наступний запит того ж користувача може піти на інший інстанс і так само прочитає все зі сховищ | — |

```mermaid
sequenceDiagram
    autonumber
    participant C as Клієнт
    participant LB as Балансувальник
    participant A as Будь-який інстанс (api-1 / api-2)
    participant R as Redis
    participant DB as PostgreSQL

    C->>LB: POST /me/episodes/63/watch<br/>Authorization: Bearer t0k3n
    LB->>A: round-robin, без прив'язки
    A->>R: GETEX session:sha256(t0k3n) EX 86400
    R-->>A: user_id=1, created_by=api-2
    A->>DB: BEGIN → SELECT title_id серії
    A->>DB: pg_advisory_xact_lock(1, title)
    A->>DB: INSERT episode_watches ON CONFLICT DO NOTHING
    A->>DB: COUNT, UPDATE user_titles.status
    A->>DB: COMMIT
    A-->>LB: 201 + X-Instance-ID: api-1
    LB-->>C: 201 {episodes_marked: 1, progress}
    Note over A: Пам'ять процесу — без змін.<br/>Наступний запит може піти на api-2.
```

### 7.4. Мульти-інстансне розгортання та ідентифікація

| Сервіс | Контейнер | Роль | Порт на хості |
|---|---|---|---|
| `lb` | `wt-lb` | балансувальник (ЛР2: Nginx, з ЛР3: HAProxy) | **8000** |
| `api-1` | `wt-api-1` | інстанс API (`INSTANCE_ID=api-1`) | 8001* |
| `api-2` | `wt-api-2` | інстанс API (`INSTANCE_ID=api-2`), **той самий образ** | 8002* |
| `migrate` | `watchtrack-migrate-1` | одноразово: міграції + демо-дані | — |
| `db` | `wt-db` | PostgreSQL | 5433* |
| `redis` | `wt-redis` | Redis (AOF, пароль) | 6380* |

\* з ЛР3 — лише в debug-режимі (`docker-compose.debug.yml`).

**Як ідентифікується вузол:**
- заголовок відповіді **`X-Instance-ID`** (`api-1` / `api-2`; без змінної середовища — hostname контейнера) і **`X-Worker-PID`**;
- `GET /health` → `{"instance": "api-1", "pid": 7, …}`;
- `served_by` у `/auth/me`, `issued_by` у `/auth/login`;
- префікс `[api-1]` у кожному рядку логу; у лозі балансувальника видно backend і вузол кожного запиту (`docker compose logs lb`).

**Перевірка round-robin:**

```bash
# Mac (Terminal)
for i in 1 2 3 4; do curl -s -D - -o /dev/null http://localhost:8000/health | grep -i x-instance-id; done
```

```powershell
# Windows (PowerShell)
1..4 | ForEach-Object { (Invoke-WebRequest http://localhost:8000/health -UseBasicParsing).Headers["X-Instance-ID"] }
```

Очікуваний результат: `api-1, api-2, api-1, api-2`.

**Як додати інстанс:** див. [ЛР3](#8-лр3-горизонтальне-масштабування-та-балансування): api-3 уже в пулі, а api-4 додається командою `docker compose --profile scale up -d api-4` без зміни конфігурації балансувальника.

### 7.5. Моделювання збоїв та тестування консистентності

Скрипти запускаються **всередині контейнера** `tester` (той самий образ, що й API), тож на Mac і Windows команди ідентичні, а Python на комп'ютері не потрібен.

#### А. Cross-Instance Consistency

```bash
docker compose run --rm tester
```

Кожен крок звертається **напряму** до конкретного інстансу (в обхід балансувальника) і перевіряє, що той бачить стан, записаний іншим:

```
 1. POST   /users                → api-1  201  ✔ користувача створено
 2. POST   /auth/login           → api-2  200  ✔ сесію видав api-2
 3. GET    /auth/me              → api-1  200  ✔ api-1 приймає сесію від api-2
 4. PUT    /me/titles/6          → api-2  201  ✔ оцінка 9 збережена
 5. GET    /me/titles            → api-1  200  ✔ api-1 бачить rating=9
 6. PUT    /me/titles/6          → api-2  200  ✔ оцінку змінено на 7
 7. GET    /me/titles            → api-1  200  ✔ api-1 бачить rating=7
 8. POST   /me/episodes/63/watch → api-1  201  ✔ серію відмічено
 9. GET    /me/titles/2/progress → api-2  200  ✔ watched=1, status=watching
10. POST   /me/episodes/63/watch → api-2  200  ✔ повтор не дублює (200)
11. GET    /trending             → api-1  200  ✔ X-Cache: HIT
12. GET    /trending             → api-2  200  ✔ X-Cache: HIT (кеш спільний)
13. POST   /auth/login           → api-1  429  ✔ 5 невдалих спроб на 2 вузлах → 429 навіть з вірним паролем
14. POST   /auth/logout          → api-1  204  ✔ сесію видалено
15. GET    /auth/me              → api-2  401  ✔ api-2 теж не приймає токен (401)
Результат: 15/15 перевірок пройдено
```

**Postman** (потрібен debug-режим із прямими портами): імпортуй `docs/postman/WatchTrack-LR2.postman_collection.json` → **Run collection**. 16 запитів, 34 перевірки, кожна звіряє `X-Instance-ID`.

**Вручну (ланцюжок POST → api-1, GET → api-2, PUT → api-2, GET → api-1; потрібен debug-режим):**

```bash
# Mac (Terminal)
TOKEN=$(curl -s -X POST http://localhost:8001/api/v1/auth/login -H "Content-Type: application/json" \
  -d '{"username":"maria","password":"watchtrack"}' | sed -E 's/.*"access_token":"([^"]+)".*/\1/')
curl -si http://localhost:8002/api/v1/auth/me -H "Authorization: Bearer $TOKEN" | grep -iE "x-instance-id|served_by"
curl -si -X PUT http://localhost:8002/api/v1/me/titles/8 -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"status":"completed","rating":8}' | grep -i x-instance-id
curl -s http://localhost:8001/api/v1/me/titles -H "Authorization: Bearer $TOKEN"
```

```powershell
# Windows (PowerShell)
$login = Invoke-RestMethod -Method Post http://localhost:8001/api/v1/auth/login -ContentType "application/json" `
  -Body '{"username":"maria","password":"watchtrack"}'
$h = @{ Authorization = "Bearer $($login.access_token)" }
Invoke-RestMethod http://localhost:8002/api/v1/auth/me -Headers $h          # served_by: api-2
Invoke-RestMethod -Method Put http://localhost:8002/api/v1/me/titles/8 -Headers $h -ContentType "application/json" `
  -Body '{"status":"completed","rating":8}'
(Invoke-RestMethod http://localhost:8001/api/v1/me/titles -Headers $h).items | Select-Object status, rating
```

#### Б. Restart / Instance Loss

Потрібні два термінали.

```bash
# Термінал 1: «марафон» — 62 відмітки серій через балансувальник (≈30 с)
docker compose run --rm tester scripts.resilience_test

# Термінал 2: поки йде марафон, аварійно вбити інстанс (SIGKILL, без graceful shutdown)
docker kill wt-api-1
```

Приклад прогону:

```
Користувач marathon_900159, сесію видав api-1
   #   серія  інстанс  HTTP  прогрес
  21      21  api-2    201   21/62 watching
  22      22  api-1    201   22/62 watching      ← останній запит до api-1
  23      23  api-2    201   23/62 watching      ← docker kill wt-api-1
  24      24  api-2    201   24/62 watching
  ...
  62      62  api-2    201   62/62 completed

Розподіл запитів: api-1: 13, api-2: 49
  ✔ усі серії відмічено: 62/62
  ✔ статус completed (зараз: completed)
  ✔ сесія пережила падіння інстансу (останній запит з тим самим токеном)
Дані не втрачено
```

Чому нічого не втрачено:
1. **Стан не був в api-1.** Сесія, яку видав саме вбитий api-1, лежить у Redis, тому api-2 її приймає.
2. **Транзакційність.** Запит, що виконувався в момент `SIGKILL`, або встиг зробити `COMMIT`, або PostgreSQL відкотив його, коли обірвалося з'єднання. Половинчастих станів немає.
3. **Failover балансувальника.** Запит, який не зміг з'єднатися з api-1, балансувальник відправляє на інший вузол (ЛР2: Nginx `proxy_next_upstream error`; з ЛР3: HAProxy `retry-on conn-failure` + `option redispatch`). Неідемпотентні методи (POST) Nginx повторює лише тоді, коли запит ще не дійшов до вузла, тому дублів не буде.
4. **Ідемпотентність.** Якщо відповідь загубилася після `COMMIT`, клієнт повторює запит (у скрипті є retry з експоненційною паузою). Повторна відмітка дає `200`, а не дубль: складений PK + `ON CONFLICT DO NOTHING`.

Повернення вузла:

```bash
docker start wt-api-1        # HAProxy знаходить вузол через Docker DNS і після 2 успішних health-check'ів повертає в пул (≈5 с)
docker compose ps
```

#### В. Додаткові сценарії

| Сценарій | Команда | Результат |
|---|---|---|
| Перезапуск Redis | `docker compose restart redis` | Сесії живі (AOF + volume `redisdata`) |
| Redis недоступний | `docker compose stop redis` | Каталог працює; тренди віддаються з БД (`X-Cache: BYPASS`); вхід → `503 state_store_unavailable`, а не «тихі» сесії в пам'яті. `/health` → `degraded` |
| Перезапуск БД | `docker compose restart db` | `pool_pre_ping` перепідключає інстанси, дані на місці |
| Обидва API впали | `docker kill wt-api-1 wt-api-2` | `503` від балансувальника (немає живих вузлів). Після `docker start` — робота триває з того самого стану |

### 7.6. Оновлена архітектура (C4 Component): кілька stateless-інстансів

```mermaid
flowchart TB
    client(["Клієнт<br/>(браузер, Postman, tester)"])
    lb["<b>Load Balancer</b><br/>round-robin · без sticky sessions<br/>failover на живий вузол"]

    subgraph i1 ["api-1 [stateless instance] · X-Instance-ID: api-1"]
        direction TB
        a1["Auth dependency<br/>token → сесія"] --> s1["Services<br/>tracking · titles · stats · auth"]
        s1 --> p1["Пули з'єднань<br/>(Ephemeral)"]
    end

    subgraph i2 ["api-2 [stateless instance] · X-Instance-ID: api-2"]
        direction TB
        a2["Auth dependency<br/>token → сесія"] --> s2["Services<br/>tracking · titles · stats · auth"]
        s2 --> p2["Пули з'єднань<br/>(Ephemeral)"]
    end

    subgraph shared ["Централізовані сховища стану (Shared / Externalized)"]
        direction LR
        redis[("<b>Redis</b><br/>session:* (TTL 24 год)<br/>cache:trending:* (TTL 60 с)<br/>login_fail:* (TTL 15 хв)")]
        pg[("<b>PostgreSQL</b><br/>users · titles · seasons · episodes<br/>user_titles · episode_watches<br/>advisory locks")]
    end

    migrate["<b>migrate</b> [one-shot job]<br/>alembic upgrade head + seed"]

    client --> lb
    lb --> a1
    lb --> a2
    p1 --> redis
    p1 --> pg
    p2 --> redis
    p2 --> pg
    migrate -. "один раз до старту API" .-> pg
```

### 7.7. Теоретичні питання

**Stateless-архітектура ≠ відсутність даних.** Stateless означає, що **процес застосунку** не зберігає між запитами стану, від якого залежить результат наступного запиту. Самі дані нікуди не зникають: вони винесені в спільні сховища (PostgreSQL, Redis), до яких однаково звертаються всі інстанси. Система загалом stateful, а stateless лише її обчислювальний шар. Тому інстанси взаємозамінні: їх можна вбивати, перезапускати й додавати, не втрачаючи нічого.

**Прихована affinity: чим небезпечна і як ми її виключили.** Affinity — це неявна прив'язка клієнта до конкретного вузла. Система тоді «працює», доки запити випадково потрапляють на той самий вузол, і ламається під час масштабування чи збою.

| Джерело affinity | Симптом | У WatchTrack |
|---|---|---|
| Сесії в пам'яті / sticky sessions | «Розлогінює» після переходу на інший вузол чи його падіння | Сесії в Redis, балансувальник без sticky-сесій (IP Hash у ЛР3 — лише як експеримент) |
| Локальний кеш | Різні відповіді від різних вузлів, «стрибки» даних | Кеш лише в Redis |
| Локальні лічильники й ліміти | Ліміт множиться на кількість вузлів | `INCR` у Redis |
| Локальні блокування | Гонки між вузлами | Advisory-lock у PostgreSQL |
| Файли на локальному диску (завантаження) | Файл є лише на одному вузлі | Не використовуємо (в аудиті є перевірка `open(…, 'w')`) |
| Побічні ефекти старту (міграції, cron у кожному вузлі) | Подвійне виконання | Окрема задача `migrate` + блокування |
| Тести лише через один вузол | Проблема не помітна до продакшну | Тести навмисно чергують вузли й вбивають їх |

**Чому непрозорий токен у Redis, а не JWT?** JWT теж не потребує стану на сервері, але його не можна відкликати до завершення терміну дії. Сесія в Redis дає миттєвий logout на всіх вузлах (крок 14–15 перевірки) і ковзний TTL, а коштує один швидкий запит до Redis. У Redis зберігається SHA-256 токена, а не сам токен.

**Консистентність.** Бізнес-дані (списки, відмітки) мають строгу консистентність: одна PostgreSQL, транзакції, блокування, тож будь-який вузол одразу бачить свіжий запис. Тренди мають **eventual consistency** (TTL 60 с): усі вузли бачать однакову, можливо трохи застарілу, версію. Для трендів це прийнятно, для списків користувача — ні.

---

## 8. ЛР3: Горизонтальне масштабування та балансування

**Мета:** пул реплік API за єдиною точкою входу. Треба порівняти алгоритми балансування, налаштувати health check'и, щоб відмова вузла не давала клієнту 5xx, і знайти наступне вузьке місце після масштабування.

### 8.1. Архітектура: клієнтський трафік, балансувальник, upstream-пул

```mermaid
flowchart TB
    client(["👤 Клієнт — браузер / Postman / curl"])

    subgraph edge ["мережа edge — єдиний опублікований порт"]
        lb["<b>HAProxy 2.8</b> — Single Entry Point :8000<br/>алгоритм: RR · LeastConn · Weighted · IP Hash<br/>health: active GET /health + passive observe<br/>retry / redispatch · maxconn 16 на вузол<br/>Runtime API :9999 · статистика :8404"]
    end

    subgraph backend ["мережа backend — internal: true, з хоста недоступна"]
        subgraph pool ["Upstream-пул (імена через Docker DNS)"]
            direction LR
            a1["api-1"] ~~~ a2["api-2"] ~~~ a3["api-3"] ~~~ a4["api-4<br/>профіль scale"]:::optional
        end
        subgraph data ["Спільні сховища"]
            direction LR
            pg[("PostgreSQL")] ~~~ rd[("Redis")]
        end
    end

    client -- "HTTP :8000" --> lb
    lb -- "запити + health check'и" --> pool
    pool --> data

    classDef optional stroke-dasharray: 5 5,opacity:0.6
```

Конфігурація балансувальника: [`docker/haproxy/haproxy.cfg`](docker/haproxy/haproxy.cfg).

### 8.2. Пул backend-сервісів (п. 2.1)

| Вимога | Як виконано |
|---|---|
| ≥ 2 репліки | `api-1`, `api-2`, `api-3` у базовій конфігурації + `api-4` у профілі `scale` |
| Спільні сховища | Усі репліки працюють з одними PostgreSQL і Redis (стан винесено в ЛР2) |
| Ізольовані життєві цикли | Окремі контейнери з окремими `restart`, healthcheck і логами. Будь-яку можна зупинити, перезапустити чи вбити незалежно від інших |
| Унікальний Instance-ID | Змінна `INSTANCE_ID` → заголовок `X-Instance-ID`, поле `instance` у `/health`, префікс у логах |

**Масштабування без перезапуску балансувальника.** HAProxy знаходить вузли за іменем через Docker DNS (`resolvers docker`, `init-addr none`). Тому:
- `docker compose --profile scale up -d api-4` — новий вузол сам стає в пул приблизно за 5 с;
- вузол, перезапущений з новим IP, теж знаходиться автоматично.

### 8.3. Єдина точка входу та інкапсуляція (п. 2.2)

| Компонент | Мережі | Порти на хості |
|---|---|---|
| `lb` (HAProxy) | `edge` + `backend` | **8000** (API), 8404 на `127.0.0.1` (статистика) |
| `api-1…3`, `db`, `redis`, `migrate` | лише `backend` (`internal: true`) | **жодних** |

- Мережа `backend` позначена `internal: true`: Docker не публікує з неї порти й не випускає трафік назовні. Клієнт фізично не має маршруту до реплік.
- Runtime API HAProxy (`:9999`) слухає лише всередині `backend`, а сторінка статистики прив'язана до `127.0.0.1`.
- Прямий доступ для розробки вмикається явно окремим файлом `docker-compose.debug.yml`.

Перевірка:

```bash
curl http://localhost:8000/health      # ✔ відповідає (через балансувальник)
curl http://localhost:8001/health      # ✘ connection refused — порту немає
docker compose ps                      # колонка PORTS: порти лише в wt-lb
```

### 8.4. Алгоритми балансування (п. 2.3)

| Алгоритм | Backend | Як обирає вузол | Коли доречний |
|---|---|---|---|
| **Round Robin** | `be_roundrobin` | По колу: api-1 → api-2 → api-3 → … | Однакові вузли, короткі однорідні запити |
| **Least Connections** | `be_leastconn` | Вузол з найменшою кількістю активних з'єднань | Різна тривалість запитів, повільні або «гарячі» вузли |
| **Weighted RR** | `be_weighted` | По колу пропорційно вагам 3 : 2 : 1 | Гетерогенне залізо (різні CPU/RAM вузлів) |
| **IP Hash** | `be_source` | `hash(IP клієнта)` → завжди той самий вузол (`hash-type consistent`) | Потрібна прив'язка (локальний кеш, WebSocket без спільного стану) |

**Як перемикати:**

```bash
# Наживо, без перезапуску HAProxy (Runtime API + map-файл):
docker compose run --rm tester scripts.lbctl algo leastconn
docker compose run --rm tester scripts.lbctl status            # активний алгоритм, стан вузлів
docker compose run --rm tester scripts.lbctl algo default      # повернути значення з .env

# Через конфігурацію: у .env змінити LB_ALGORITHM=leastconn і перестворити балансувальник
docker compose up -d lb
```

Перевірити, який алгоритм обробив запит, можна за заголовком `X-LB-Backend`.

**Розподіл по Instance ID:**

```bash
# Mac (Terminal)
for i in $(seq 12); do curl -s -D - -o /dev/null http://localhost:8000/health | grep -i x-instance-id; done | sort | uniq -c
```

```powershell
# Windows (PowerShell)
1..12 | ForEach-Object { (Invoke-WebRequest http://localhost:8000/health -UseBasicParsing).Headers["X-Instance-ID"] } | Group-Object | Select-Object Name, Count
```

#### Автоматичні експерименти

Одна команда проводить усі експерименти й друкує Markdown-таблиці, готові до вставки у звіт:

```bash
docker compose run --rm tester scripts.lb_experiments                 # усе (~3–4 хв)
docker compose run --rm tester scripts.lb_experiments --only algorithms
docker compose run --rm tester scripts.lb_experiments --only asymmetric
docker compose run --rm tester scripts.lb_experiments --only scale
```

Навантаження генерує `scripts/loadtest.py` — асинхронний HTTP-клієнт з keep-alive. Він рахує RPS, p50/p90/p95/p99 і розподіл за `X-Instance-ID`.

> **Про цифри нижче.** Таблиці експериментів 1–3 і тест відмови отримано на ПК автора (Windows, Docker Desktop + WSL 2): усі контейнери й генератор навантаження працювали на одній машині. Абсолютні значення RPS залежать від заліза. Висновки щодо поведінки алгоритмів від нього не залежать. Повторити: `docker compose run --rm tester scripts.lb_experiments`.

#### Експеримент 1. Розподіл запитів (1200 запитів, 12 з'єднань, `lab/work?cpu_ms=2`)

| Алгоритм | api-1 | api-2 | api-3 | RPS | p95, мс | 5xx |
|---|---|---|---|---|---|---|
| Round Robin | 33.3% | 33.3% | 33.3% | 913.9 | 19.7 | 0 |
| Weighted RR (3:2:1) | 50.0% | 33.3% | 16.7% | 656.5 | 35.5 | 0 |
| Least Connections | 33.5% | 33.2% | 33.2% | 885.6 | **15.5** | 0 |
| IP Hash (source) | 0.0% | 100.0% | 0.0% | 334.6 | 39.4 | 0 |

- **Round Robin** розподіляє рівно 1/3, бо в HAProxy один спільний лічильник черги.
- **Least Connections** на однакових вузлах дає практично той самий розподіл (33.5 / 33.2 / 33.2%), але **найнижчий p95** (15.5 мс): він оминає вузол, який саме зайнятий довшим запитом.
- **Weighted RR** точно відтворює ваги 3 : 2 : 1 (50 / 33 / 17%). Але вузли насправді **однакові**, тому api-1 отримав половину трафіку й став вузьким місцем: RPS упав з 914 до 657, а p95 зріс з 19.7 до 35.5 мс. Ваги мають відповідати реальній потужності вузлів, інакше вони шкодять.
- **IP Hash** відправив 100% трафіку на api-2, бо всі запити йшли з однієї IP-адреси генератора. Пропускна здатність упала до третини (335 проти 914 RPS): працював один вузол із трьох. Це і є ризик прив'язки за IP. За NAT, корпоративним проксі чи мобільним оператором тисячі користувачів мають одну IP і всі потрапляють на один вузол.

#### Експеримент 2. Асиметричне навантаження: api-3 повільніший на 150 мс

Запит `GET /api/v1/lab/work?io_ms=20&slow_instance=api-3&slow_ms=150`: на api-1 і api-2 він займає 20 мс, на api-3 — 170 мс. 40 з'єднань, 15 с на прогін.

| Алгоритм | Ліміт на вузол | RPS | p50, мс | p90, мс | p95, мс | p99, мс | Частка api-1 / api-2 / api-3 |
|---|---|---|---|---|---|---|---|
| Round Robin | немає | 545.9 | 22.9 | **172.6** | 173.0 | 174.0 | 33.3% / 33.3% / **33.3%** |
| Least Connections | немає | **1205.6** | 22.7 | **25.4** | 172.0 | 173.6 | 46.7% / 46.7% / **6.6%** |
| Round Robin | maxconn 16 | 1161.2 | 22.2 | 24.3 | 171.9 | 172.7 | 46.0% / 46.0% / 7.9% |
| Least Connections | maxconn 16 | 1219.1 | 22.5 | 24.5 | 171.8 | 172.9 | 46.8% / 46.7% / 6.5% |

**Аналіз:**
1. **Round Robin «сліпий» до продуктивності вузла.** Повільний api-3 отримує ту саму третину трафіку, тож кожен третій запит повільний: p90 = 172.6 мс. Клієнтські з'єднання «застрягають» на api-3, і загальна пропускна здатність падає до 546 RPS. Швидкі api-1 і api-2 при цьому простоюють — це погана утилізація ресурсів.
2. **Least Connections адаптується автоматично.** На повільному вузлі накопичуються активні з'єднання, тому він отримує нові запити рідше (6.6% замість 33%). Результат: **RPS ×2.21** (1206 проти 546) і **p90 у 6.8 раза нижчий** (25.4 проти 172.6 мс).
3. **p95/p99 однакові для всіх варіантів (~172 мс).** Поки повільний вузол обслуговує понад 1–5% трафіку, хвіст розподілу визначається саме ним. Least Connections зменшує кількість повільних запитів, але не прибирає їх. Щоб покращити p99, повільний вузол треба виключити (drain через `lbctl disable`, зменшити вагу) або виправити причину повільності.
4. **`maxconn` на вузол робить навіть Round Robin адаптивним.** Коли всі 16 слотів api-3 зайняті, HAProxy тримає запит у черзі й віддає його першому вільному вузлу. RR з лімітом майже наздоганяє Least Connections (1161 проти 1219 RPS, p90 24.3 проти 24.5 мс). Ліміт з'єднань на вузол — механізм захисту вузла, а не алгоритм, але на практиці він сильно впливає на розподіл.

**Висновок щодо вибору алгоритму для WatchTrack.** Запити API мають різну тривалість: сторінка тайтлу — кілька SQL, тренди — кеш, статистика — важкий агрегат. Тому оптимальний **Least Connections + maxconn на вузол**. Round Robin лишено за замовчуванням лише для демонстрації перемикання на захисті. Weighted потрібен, коли вузли різної потужності. IP Hash для stateless-системи не потрібен і шкідливий за NAT.

### 8.5. Health check'и та відмовостійкість (п. 2.4)

| Механізм | Налаштування | Що дає |
|---|---|---|
| **Readiness** `GET /health` | Перевіряє `SELECT 1` у PostgreSQL і `PING` у Redis. 503, якщо недоступна БД | HAProxy виключає вузол, який не може обслуговувати запити |
| **Liveness** `GET /health/live` | Лише «процес живий» | Docker healthcheck. Не залежить від БД, щоб падіння БД не викликало шторм рестартів |
| **Active check** | `option httpchk GET /health`, `inter 1s fall 2 rise 2`, `timeout check 2s` | Вузол виключається після 2 невдач поспіль (≈2–3 с) і повертається після 2 успіхів |
| **Passive check** | `observe layer7 error-limit 5 on-error mark-down` | 5 помилок 5xx поспіль на реальному трафіку — вузол DOWN, навіть між активними перевірками |
| **Повтор на іншому вузлі** | `retries 3`, `option redispatch`, `retry-on conn-failure empty-response response-timeout` | Запит до мертвого вузла непомітно для клієнта виконується на живому |
| **Безпека повторів** | `http-request disable-l7-retry if { method POST PATCH }` | Див. нижче |
| **Захист вузла** | `maxconn 16` на вузол, `timeout queue 15s` | Перевантажений вузол не накопичує чергу, а надлишок чекає в HAProxy |

**Безпечні повтори: чому POST/PATCH обробляються окремо.** Я перевірив поведінку HAProxy окремим тестом (завислий і швидкий сервер). З `retry-on response-timeout` HAProxy **повторює і POST**: завислий вузол отримав запит і міг його виконати, а HAProxy відправив той самий POST на інший вузол. Для неідемпотентної операції, наприклад створення тайтлу, це дубль. Тому політика така:

| Ситуація | GET/PUT/DELETE | POST/PATCH |
|---|---|---|
| Вузол не приймає з'єднання (`conn-failure`) — запит гарантовано НЕ дійшов | повтор | повтор |
| Вузол закрив з'єднання / не відповів вчасно — запит МІГ виконатися | повтор | **без повтору** → клієнт отримує 502/504 і вирішує сам |

Ідемпотентні POST нашого API (відмітка серії: `ON CONFLICT DO NOTHING`) клієнт повторює сам, як `resilience_test` з ЛР2.

**«Смертельна спіраль» health check'ів (виявлено під час розробки).** Перший прогін scale-out з одним вузлом на тестовому стенді дав 66 399 відповідей 503. Механізм такий:
1. CPU-bound запити заблокували event loop єдиного процесу;
2. черга на вузлі виросла настільки, що `/health` не вкладався в `timeout check`;
3. HAProxy позначив вузол DOWN, а інших вузлів у пулі не було.

Виправлення — `maxconn 16` на вузол: надлишок чекає в черзі HAProxy, а не на вузлі, і health check проходить швидко. Після цього в усіх прогонах 0 помилок 5xx. Висновок: агресивні таймаути health check'ів і перевантажений вузол разом дають каскадну відмову. Ліміт з'єднань на вузол обов'язковий.

#### Експеримент з відмовою вузлів під навантаженням

```bash
# Термінал 1: 40 секунд навантаження, статистика щосекунди
docker compose run --rm tester scripts.loadtest --duration 40 --live --path /api/v1/titles/1

# Термінал 2, під час навантаження:
docker stop wt-api-2      # штатна зупинка (SIGTERM)
docker kill wt-api-3      # аварійне вбивство (SIGKILL), запити в обробці обриваються
docker start wt-api-2 wt-api-3
docker pause wt-api-1     # «завислий» вузол: з'єднання приймає, але не відповідає
docker unpause wt-api-1
```

**Результат** (40 с, 16 з'єднань, `GET /api/v1/titles/1`; під час прогону api-2 зупинявся `docker stop`, api-3 вбивався `docker kill`, потім обидва запускались `docker start`):

| Запитів | Успішних | 5xx | Мережеві помилки | p50, мс | p95, мс | p99, мс | max, мс |
|---|---|---|---|---|---|---|---|
| 3862 | **3862** | **0** | **0** | 43.1 | 541.8 | 769.8 | 1678.4 |

Фрагмент щосекундного журналу (`--live`): видно, як вузли виходять з пулу й повертаються, а колонки помилок увесь час нульові.

```
 сек    RPS  5xx мережа  розподіл по інстансах
   2     26    0      0  api-1:26                         ← api-2, api-3 поза пулом
   4    485    0      0  api-1:228  api-2:257             ← api-2 повернувся після docker start
   9     35    0      0  api-1:28  api-2:7                ← docker stop wt-api-2: запити, що виконуються, завершуються
  10     24    0      0  api-1:24                         ← api-2 виключено, трафік на api-1
  14     24    0      0  api-1:13  api-3:11               ← api-3 у пулі
  17    717    0      0  api-1:247  api-2:237  api-3:233  ← усі три вузли
  30    161    0      0  api-1:108  api-2:34  api-3:19
  31    314    0      0  api-1:314                        ← api-2 і api-3 знову поза пулом
```

Висновки:
- **Зупинений чи вбитий вузол** виключається без жодної помилки для клієнта. Запит, що не зміг з'єднатися з мертвим вузлом, HAProxy одразу повторює на живому (`retry-on conn-failure`, `redispatch`). Вузол повертається в пул сам після `docker start` і двох успішних health check'ів.
- **Максимальна затримка 1.7 с.** Це запити, що виконувались на вузлі в момент зупинки: вони дочекалися повтору, але не впали.
- **Пропускна здатність у цьому прогоні коливалась** від ~25 до ~700 RPS. Це не пов'язано зі станом пулу: просідання є і на інтервалі 19–29 с, коли всі три вузли були в пулі. Причина — обмеження ресурсів хоста (Docker Desktop/WSL 2, генератор навантаження на тій самій машині), а не балансування. На коректність це не вплинуло: 0 помилок.
- **Завислий вузол** (`docker pause`, перевірено під час розробки) — найгірший випадок. Він приймає з'єднання, тож помилка виявляється лише через таймаут: ≈4 с падіння пропускної здатності, max latency ≈5 с (`timeout server 5s` + повтор), але 0 помилок для клієнта. Коротший `timeout server` і `timeout check` прискорюють виявлення, але збільшують ризик хибних спрацювань під навантаженням (див. «смертельну спіраль»).

#### Деградація залежностей

| Що впало | Поведінка пулу |
|---|---|
| Один вузол втратив зв'язок з БД | Його `/health` → 503 → DOWN, решта працює |
| PostgreSQL для всіх | Усі `/health` → 503 → HAProxy відповідає 503 одразу, а не таймаутами (fail fast) |
| Redis | `/health` → 200 `degraded`: вузли лишаються в пулі, каталог працює, вхід → 503 (ЛР2). Виключати всі вузли через спільну залежність безглуздо |

### 8.6. Scale-out: 1 → 2 → 3 вузли (п. 2.5)

Кількість вузлів у пулі змінюється через Runtime API (`set server … state maint/ready`). Алгоритм — Least Connections, 12 с на прогін.

| Сценарій | Вузлів | RPS | Прискорення | p50, мс | p95, мс | p99, мс | 5xx | З'єднань з БД |
|---|---|---|---|---|---|---|---|---|
| CPU-bound (`lab/work?cpu_ms=10`) | 1 | 84.1 | ×1.00 | 366.3 | 536.6 | 548.2 | 0 | 24 / 100 |
| CPU-bound | 2 | 128.1 | ×1.52 | 217.5 | 428.0 | 474.4 | 0 | 39 / 100 |
| CPU-bound | 3 | 243.4 | **×2.89** | 131.1 | 143.7 | 170.0 | 0 | 39 / 100 |
| Каталог з БД (`GET /titles/{1..10}`) | 1 | 203.5 | ×1.00 | 213.7 | 353.0 | 389.4 | 0 | 31 / 100 |
| Каталог з БД | 2 | 530.1 | ×2.60 | 87.8 | 118.3 | 162.4 | 0 | 31 / 100 |
| Каталог з БД | 3 | 693.3 | **×3.41** | 66.2 | 85.3 | 97.3 | 0 | 31 / 100 |

Що видно:
- **CPU-bound:** 3 вузли дають ×2.89 при ідеальних ×3, тобто ефективність ≈96%. Теоретична межа одного процесу — 100 RPS (1000 мс / 10 мс CPU на запит); один вузол дав 84. Прогін з двома вузлами (×1.52) помітно нижчий за очікувані ≈×2. Це один 12-секундний прогін на машині, де генератор навантаження ділить CPU з вузлами, тож його варто вважати шумом вимірювання (повторний прогін: `scripts.lb_experiments --only scale`).
- **Каталог з БД масштабується надлінійно** (×3.41 на 3 вузлах). Один вузол тут перевантажений: 48 з'єднань на один процес Python, p95 = 353 мс, більшість часу запити стоять у черзі. Розподіл на три процеси прибирає черги, і кожен вузол працює в ефективнішому режимі. Тому прискорення відносно перевантаженої бази перевищує кількість вузлів. Водночас **затримка впала в 4 рази** (p95 353 → 85 мс).
- **Помилок 5xx немає в жодній конфігурації**, з'єднань з БД — до 39 зі 100.

Щоб побачити завантаження ресурсів, під час експерименту в іншому терміналі виконай:

```bash
docker stats wt-lb wt-api-1 wt-api-2 wt-api-3 wt-db wt-redis
```

### 8.7. Наступне вузьке місце після масштабування compute-шару

**Що показали вимірювання:**
- На 3 вузлах обидва сценарії ще масштабуються майже лінійно або краще: CPU-bound ×2.89, каталог з БД ×3.41. Отже, **при 3 вузлах і ~700 RPS спільні сховища ще не обмежують систему**. Межа поки що в CPU процесів застосунку, і додавання реплік API допомагає.
- **З'єднання з БД зростають з кількістю реплік:** 24 → 39 зі 100 для CPU-bound сценарію. Кожна репліка тримає власний пул (до `pool_size + max_overflow` = 20 з'єднань).
- Під час розробки на стенді з 2 vCPU (`docker stats`, максимум): репліки API — 95–100% CPU, PostgreSQL — до 57%, HAProxy — <10% на ~1000 RPS, Redis — <4%. **Балансувальник і Redis далекі від межі**, а PostgreSQL навантажується пропорційно до RPS.

**Висновок: наступне обмеження після масштабування compute-шару — PostgreSQL** (кількість з'єднань і CPU одного primary). Поки реплік мало, вони цієї межі не досягають. Але кожна нова репліка лінійно додає з'єднання і SQL-навантаження на одну спільну БД, тож межа наступить раніше за межі балансувальника чи Redis. Розрахунок за з'єднаннями: 5 реплік × 20 = 100 = `max_connections`, тобто вже **5-та репліка** може вичерпати з'єднання. Кандидати в порядку пріоритету:

| Кандидат | Чому стає обмеженням | Ознаки | Як усувати (наступні ЛР) |
|---|---|---|---|
| **1. PostgreSQL (CPU, I/O)** | Один primary на всі репліки. Кожна нова репліка API додає SQL-навантаження на ту саму БД | RPS не росте з кількістю реплік, CPU БД росте, p99 «плаває» | Кеш сторінок тайтлів (BN-3), read-репліки для читання, денормалізовані лічильники |
| **2. Пул з'єднань з БД** | Кожна репліка тримає до `pool_size + max_overflow` = 20 з'єднань. 5 реплік × 20 = 100 = `max_connections` | `QueuePool limit reached`, `too many clients already` | PgBouncer (transaction pooling), менші пули на репліку |
| **3. Shared Storage Locks / WAL** | Запис (відмітки серій) іде в один primary: fsync WAL на кожен COMMIT, advisory-lock на (user, title) | Запис не масштабується реплікацією API | Черга подій і батч-вставки (BN-2), асинхронна обробка |
| 4. Балансувальник (CPU) | Один процес HAProxy тримає десятки тисяч RPS на ядро | Зараз <10% CPU — не обмеження | При потребі — `nbthread`, кілька балансувальників (див. 8.8) |
| 5. Redis | Однопотоковий, ~100 тис. операцій/с; кожен автентифікований запит — 1 `GETEX` | Зараз <4% CPU — далеко від межі | Redis Cluster, локальний короткий кеш сесій |
| 6. Network I/O | Усе на одному хості, через bridge-мережу | Не спостерігається | — |

Горизонтальне масштабування stateless-шару дешеве й ефективне, доки обмеження в CPU застосунку. Щойно навантаження впирається в спільний stateful-компонент (БД), нові репліки API перестають допомагати. Масштабувати тоді треба вже шар даних.

### 8.8. Балансувальник як Single Point of Failure

Зараз HAProxy — **єдина точка відмови**: усі репліки API живі, але без балансувальника клієнт до них не дістанеться. Способи усунення:

**1. Keepalived / VRRP (active–passive).** Два вузли HAProxy з однаковою конфігурацією і спільна **віртуальна IP-адреса (VIP)**. За протоколом VRRP master щосекунди розсилає оголошення. Якщо оголошення зникають (вузол чи HAProxy впав, перевіряється скриптом `track_script`), backup за 1–3 с забирає VIP собі і розсилає gratuitous ARP. Клієнти продовжують ходити на ту саму IP.

```mermaid
flowchart LR
    c(["Клієнти"]) -- "VIP 10.0.0.100" --> vip{{"Віртуальна IP<br/>(VRRP)"}}
    vip --> lb1["HAProxy #1<br/>Keepalived MASTER<br/>priority 101"]
    vip -. "failover 1–3 с" .-> lb2["HAProxy #2<br/>Keepalived BACKUP<br/>priority 100"]
    lb1 <-. "VRRP-оголошення" .-> lb2
    lb1 --> pool["Пул api-1…N"]
    lb2 --> pool
```

- Плюси: прозоро для клієнтів, швидкий failover, без зміни DNS.
- Мінуси: обидва вузли мають бути в одній L2-мережі (один сегмент чи дата-центр). У режимі active–passive резервний вузол простоює.

**2. DNS Round Robin.** Кілька A-записів `api.watchtrack.ua` → IP різних балансувальників (можна в різних дата-центрах).
- Плюси: просто, працює між регіонами, розподіляє навантаження між балансувальниками (active–active).
- Мінуси: DNS не перевіряє здоров'я. Мертва IP лишається в записах, доки її не приберуть, а клієнти й резолвери кешують записи на TTL. Частина клієнтів отримує помилки, доки не спробує іншу адресу. Зазвичай DNS RR поєднують з DNS health checks (Route 53, Cloudflare) і коротким TTL.

**3. Інші підходи:** керований хмарний балансувальник (AWS ALB/NLB, GCP LB — уже розподілений між зонами), Anycast (одна IP оголошується з кількох точок через BGP), active–active пара Keepalived з двома VIP + DNS RR на обидві.

**Для WatchTrack:** у межах одного дата-центру — пара HAProxy + Keepalived (VIP). Для кількох регіонів — DNS з health check'ами поверх таких пар.

### 8.9. Сценарій демонстрації на захисті

```bash
docker compose up --build -d && docker compose ps

# 1. Балансування: розподіл по Instance ID (Mac: цикл з curl з розділу 8.4; Windows: PowerShell)
docker compose run --rm tester scripts.loadtest -n 600 -c 6         # таблиця розподілу api-1/2/3
#    + сторінка статистики http://localhost:8404

# 2. Live-переключення алгоритму
docker compose run --rm tester scripts.lbctl algo leastconn
docker compose run --rm tester scripts.lb_experiments --only asymmetric   # RR vs LC з повільним вузлом

# 3. Симуляція аварії
docker compose run --rm tester scripts.loadtest --duration 40 --live      # термінал 1
docker kill wt-api-2                                                      # термінал 2
docker start wt-api-2

# 4. Інкапсуляція
curl http://localhost:8001/health    # недоступно — порти реплік закриті
```

---

## 9. ЛР4: Розподілене кешування

**Мета:** розвантажити PostgreSQL на read-intensive сценаріях спільним для всіх реплік кешем у Redis. Реалізувати Cache-Aside, детерміновані ключі, TTL, явну інвалідацію при записі та роботу системи без кешу (fallback).

**Коротко, що зроблено:**
- окремий контейнер **`wt-cache`** (Redis 7) у мережі `backend`, спільний для `api-1…api-4`;
- модуль [`app/cache.py`](app/cache.py): Cache-Aside, TTL з jitter, захист від Cache Stampede, circuit breaker;
- кешуються сторінка тайтлу, сезон, сторінки каталогу і тренди. Кожна мутація після `COMMIT` видаляє саме ті ключі, які зробила застарілими;
- заголовки **`X-Cache: HIT | MISS | BYPASS`** і **`X-Cache-Key`**, логи операцій, лічильники на `GET /api/v1/lab/cache/stats`;
- скрипт [`scripts/cache_demo.py`](scripts/cache_demo.py) показує всі пункти захисту і друкує таблиці для звіту.

### 9.1. Аналіз і вибір об'єктів кешування (п. 2.1)

Кешувати варто там, де читань значно більше, ніж записів, коротка застарілість не шкодить, а обчислення дороге. Декомпозиція ендпоінтів WatchTrack за цими критеріями:

| Ендпоінт | Частота читання | Що його змінює (запис) | Допустима застарілість | Вартість для БД | Рішення |
|---|---|---|---|---|---|
| **`GET /titles/{id}`** — сторінка тайтлу | **найвища**: у «ніч прем'єри» тисячі людей оновлюють *одну й ту саму* сторінку (крок 1 сценарію, розділ 4) | правка тайтлу, новий сезон/серія, зміна оцінки чи статусу в чиємусь списку — рідко | секунди; після власної зміни — 0 | 3 SQL, зокрема `AVG(rating)`, `COUNT(...)` по **всіх** записах `user_titles` тайтлу (BN-3) | ✅ **головний сценарій** |
| `GET /trending` | кожне відкриття головної | кожна відмітка будь-якого користувача (сотні/с) | 60 с: тренди за 7 днів помітно не змінюються за хвилину | найважчий агрегат системи (BN-1) | ✅ кешувався з ЛР2, перенесено в новий шар |
| `GET /titles/{id}/seasons/{n}` | часто (крок 2 сценарію прем'єри) | лише вихід нової серії | 0 після зміни | JOIN сезону й серій | ✅ |
| `GET /titles?…` — каталог | часто, але комбінацій параметрів дуже багато | створення, зміна, видалення тайтлу | хвилини | `ILIKE` + `COUNT(*)` + `OFFSET` (BN-4) | ✅ популярні комбінації, короткий TTL |
| `GET /me/titles/{id}/progress`, `/me/stats` | часто, але **персонально** | кожна відмітка цього ж користувача | 0: користувач має одразу бачити свою відмітку | помірна | ❌ ключ на кожного користувача дає низький hit ratio, а інвалідувати довелося б на кожну відмітку |
| `GET /auth/me` (сесія) | кожен запит | — | — | — | вже в Redis, але це **стан**, а не кеш (ЛР2) |
| `POST` / `PUT` / `PATCH` / `DELETE` | — | — | — | — | ❌ записи не кешуються, вони інвалідують кеш |

**Чому сторінка тайтлу.** Співвідношення читань і записів. За оцінкою з розділу 4 у пік це **~8 000 читань/с** по одному тайтлу. Записів, що змінюють сторінку тайтлу, мало: вона залежить від `titles`, `seasons`, `episodes` і `user_titles`, але **не** від `episode_watches`. Тому з ~850 відміток серій на секунду кеш інвалідує лише ті, що змінили статус у списку (перша серія → `watching`, остання → `completed`), а таких одиниці. Без кешу ж кожен перегляд сторінки рахує агрегати по сотнях тисяч рядків. Вимірювання (9.6): **×34** на один запит і **×17.7** RPS під навантаженням.

### 9.2. Інтеграція розподіленого кешу (п. 2.2)

Кеш — окремий контейнер `wt-cache` у мережі `backend` (див. `docker-compose.yml`). Усі репліки отримують однаковий `CACHE_URL=redis://:…@cache:6379/0`, тому доступ до кешу рівноправний: значення, яке поклав `api-1`, одразу віддає `api-2` (крок 3–4 у `cache_demo`).

**Чому окремий Redis, а не той, де сесії (ЛР2).** Сесії й кеш мають протилежні вимоги:

| | `wt-redis` — **стан** (ЛР2) | `wt-cache` — **кеш** (ЛР4) |
|---|---|---|
| Що зберігає | сесії, лічильники невдалих входів | **копії** даних з PostgreSQL |
| Втрата даних | недопустима: усіх розлогінить | допустима: дані перерахуються з БД |
| Persistence | AOF + volume `redisdata` | **вимкнено** (`--save "" --appendonly no`): після перезапуску кеш порожній і не віддасть застарілого |
| Нестача пам'яті | витіснення заборонене | `maxmemory 64mb` + **`allkeys-lfu`**: витісняються найрідше читані ключі |
| Без нього | вхід → `503`, каталог працює | **усе працює**, читання йдуть у БД (`X-Cache: BYPASS`) |
| `depends_on` у реплік | так | **ні**: кеш — необов'язкова залежність |

Якщо поставити кеш в один Redis із сесіями, то при `allkeys-*` під тиском пам'яті Redis почав би витісняти сесії, а при `noeviction` запис у кеш падав би з помилкою OOM.

### 9.3. Реалізація Cache-Aside (п. 2.3)

Код: `CacheClient.get_or_load()` у [`app/cache.py`](app/cache.py). Сервіси викликають його так:

```python
# app/services/titles.py
return await cache.get_or_load(
    title_key(title_id),  # wt:v1:catalog:title:1
    TitleDetails,  # модель для (де)серіалізації JSON
    lambda: get_title_details(session, title_id),  # «як прочитати з БД» — викликається лише при MISS
    settings.cache_ttl_title_seconds,  # 300 с
    entity="title",
)
```

```mermaid
sequenceDiagram
    autonumber
    participant C as Клієнт
    participant LB as HAProxy
    participant A as api-N (будь-який)
    participant K as Redis-кеш (wt-cache)
    participant DB as PostgreSQL

    C->>LB: GET /api/v1/titles/1
    LB->>A: Least Connections / RR
    A->>K: GET wt:v1:catalog:title:1  (1. Key Lookup)
    alt Cache Hit
        K-->>A: JSON
        A-->>C: 200 · X-Cache: HIT (~1 мс, БД не чіпаємо)
    else Cache Miss
        K-->>A: nil
        A->>K: SET …:title:1:lock NX PX 3000  (захист від stampede)
        A->>DB: SELECT тайтл, сезони, AVG/COUNT
        DB-->>A: рядки
        A->>K: SET wt:v1:catalog:title:1 JSON EX 300±10%
        A->>K: DEL …:title:1:lock
        A-->>C: 200 · X-Cache: MISS (~40 мс)
    else Redis недоступний (помилка або circuit breaker)
        A->>DB: SELECT … напряму
        A-->>C: 200 · X-Cache: BYPASS
    end
```

**Покроково:**
1. **Key Lookup.** `GET` ключа (одним pipeline разом з лічильником метрик — один round-trip).
2. **Cache Hit.** JSON → Pydantic-модель → відповідь. До PostgreSQL запит не доходить.
3. **Cache Miss.** Запит бере короткий lock (`SET …:lock NX PX 3000`), читає з БД і кладе результат з TTL. Якщо lock уже зайнятий (той самий ключ саме рахує інший запит, можливо на іншому інстансі), запит до 300 мс чекає готового значення, а не йде в БД. Перевірено: **60 одночасних холодних запитів на 3 інстанси → 1 звернення до БД**, 59 відповідей `HIT`.
4. **Помилка Redis.** Відповідь з БД (`BYPASS`), а circuit breaker на 5 с вимикає звернення до Redis, щоб кожен запит не чекав таймаут з'єднання (0.25 с).

**Що кладемо в кеш:** готову відповідь API (JSON серіалізованої Pydantic-моделі), а не ORM-об'єкти. Так HIT не потребує ні БД, ні повторної серіалізації, а будь-який інстанс читає те, що поклав інший.

**404 не кешуються:** `NotFoundError` з loader'а проходить наскрізь, і в кеш нічого не потрапляє (див. Cache Penetration у 9.9).

### 9.4. Схема ключів і політика TTL (п. 2.4)

**Шаблон:** `wt:v1:<domain>:<entity>:<id>[:<params>]`

| Ключ | Приклад | Що лежить |
|---|---|---|
| `wt:v1:catalog:title:{title_id}` | `wt:v1:catalog:title:1` | сторінка тайтлу (`TitleDetails`) |
| `wt:v1:catalog:season:{title_id}:{number}` | `wt:v1:catalog:season:1:2` | сезон 2 тайтлу 1 зі списком серій |
| `wt:v1:catalog:list:{ver}:{params_hash}` | `wt:v1:catalog:list:1796071263475416290:58f6ba28216f4e25` | сторінка каталогу з фільтрами |
| `wt:v1:stats:trending:{ver}:d{days}:l{limit}:t{type}` | `wt:v1:stats:trending:179…147:d7:l10:tall` | тренди |
| `wt:v1:catalog:list:ver`, `wt:v1:stats:trending:ver` | — | поточна версія простору ключів (див. нижче) |
| `{ключ}:lock` | `wt:v1:catalog:title:1:lock` | lock перерахунку (stampede), живе ≤ 3 с |
| `wt:v1:metrics:cache` | — | HASH лічильників HIT/MISS/інвалідацій |

**Чому колізії виключені:**
- **Префікс `wt`** відділяє простір застосунку, **`v1`** — версію формату даних. Змінилася схема відповіді (нове поле) → `v2`, і старі значення просто перестають читатися та зникають за TTL, без ручного очищення.
- **domain:entity** (`catalog:title`, `catalog:season`, `stats:trending`) не дає ключам різних сутностей з однаковим id збігтися: `title:1` ≠ `season:1:1`.
- **У ключі є ВСІ параметри, що впливають на відповідь.** Для каталогу їх 7 (`type`, `genre`, `year`, `q`, `sort`, `limit`, `offset`). Вони нормалізуються (регістр, зайві пробіли), серіалізуються в канонічний JSON з відсортованими ключами і хешуються: `sha1(…)[:16]`, тобто 64 біти. `?genre=Drama&type=series` і `?type=series&genre=drama` дають **один** ключ, бо результат БД для них однаковий. Імовірність колізії 64-бітного хешу на тисячах комбінацій мізерна (~10⁻¹²).
- **Версія простору ключів (`ver`) для списків.** Будь-яка зміна каталогу може зачепити тисячі різних сторінок-комбінацій. Шукати й видаляти їх (`SCAN`/`KEYS`) дорого, тому мутація просто записує нову версію (`SET …:ver <time_ns>`). Усі старі сторінки стають недосяжними за O(1) і зникають за TTL або витісняються LFU. Версія — це час у наносекундах, а не лічильник: навіть якщо ключ версії витіснять, нова версія буде унікальною і система не повернеться до старих сторінок.

**Регламент TTL** (налаштовується в `.env`):

| Дані | TTL | Явна інвалідація | Обґрунтування |
|---|---|---|---|
| Сторінка тайтлу | **300 с** ± 10% | так, при кожній мутації, що її стосується | Свіжість після запису гарантує інвалідація. TTL — лише страховка на випадок пропущеної інвалідації (Redis «блимнув» під час запису), тобто максимальний час застарілості в найгіршому випадку |
| Сезон | **600 с** ± 10% | так (нова серія, видалення тайтлу) | змінюється вкрай рідко |
| Сторінка каталогу | **120 с** ± 10% | так (зміна версії) | комбінацій параметрів багато, тож короткий TTL обмежує пам'ять (рідкісні комбінації швидко зникають) |
| Тренди | **60 с** ± 10% | лише при перейменуванні/видаленні тайтлу | **Expiration**: агрегат змінюється з кожною відміткою, інвалідувати на кожну відмітку = не мати кешу. Бізнес допускає хвилинне запізнення |

**±10% jitter** (`ttl_with_jitter`): ключі, покладені одночасно (наприклад, після холодного старту), протухають у різний час, а не всі разом. Це захист від Cache Avalanche.

### 9.5. Інвалідація кешу (п. 2.5)

Принцип: **запис → `COMMIT` у PostgreSQL → `UNLINK` залежних ключів** (або зміна версії простору). Наступне читання дає `MISS` і кладе в кеш свіже значення.

| Операція | Де в коді | Що інвалідується |
|---|---|---|
| `POST /titles` | `titles.create_title` | версія списків каталогу (новий тайтл має з'явитися в каталозі) |
| `PATCH /titles/{id}` | `titles.update_title` | `title:{id}` + версії каталогу **і трендів** (назва є в картках трендів) |
| `DELETE /titles/{id}` | `titles.delete_title` | `title:{id}`, **усі** `season:{id}:*` (номери читаються до видалення) + версії каталогу й трендів |
| `POST /titles/{id}/seasons` | `titles.add_season` | `title:{id}` (список сезонів), `season:{id}:{n}` |
| `POST …/seasons/{n}/episodes` | `titles.add_episode` | `title:{id}` (`episodes_count`), `season:{id}:{n}` (список серій) |
| `PUT /me/titles/{id}`, `PUT /users/{u}/titles/{id}` | `tracking.upsert_user_title` | `title:{id}` (`avg_rating`, `ratings_count`, `viewers_count`) |
| `DELETE /me/titles/{id}` | `tracking.remove_user_title` | `title:{id}` |
| `POST/DELETE …/episodes/{e}/watch`, `POST …/seasons/{s}/watch` | `tracking.mark_* / unmark_episode` | `title:{id}` **лише якщо змінився статус** у списку (`_sync_status` повертає прапорець) |

**Рішення, які варто пояснити на захисті:**
1. **Інвалідація в сервісному шарі, а не в роутерах.** І `/me/…`, і `/users/{id}/…`, і `scripts/seed.py` викликають ті самі сервіси, тож жоден шлях запису не обходить інвалідацію.
2. **Після `COMMIT`, а не до.** Якщо видалити ключ до коміту, паралельний читач може встигнути покласти в кеш *старі* дані з БД (транзакція ще не видима), і вони житимуть до кінця TTL.
3. **Видаляємо (`DEL`), а не оновлюємо (`SET` нового значення).** Два паралельні записувачі можуть виконати `SET` у зворотному порядку, і в кеші залишиться старіша версія. `DEL` ідемпотентний, а свіже значення лінива загрузка покладе сама.
4. **Інвалідація виконується навіть при відкритому circuit breaker.** Записи рідкісні, а пропущена інвалідація означає застарілі дані до TTL.
5. **Відмітка серії, що не змінила статус, кеш не чіпає.** Сторінка тайтлу від `episode_watches` не залежить, тож у «ніч прем'єри» кеш не «вимивається» потоком відміток.

**Межі консистентності (чесно):**
- *Гонка «читач з MISS vs записувач»:* читач прочитав з БД старе значення, записувач закомітив і видалив ключ, а тоді читач поклав старе. Вікно — мілісекунди, наслідок обмежений TTL (300 с). Повне усунення — «відкладене повторне видалення» (delayed double delete) або версіонування значень. Для сторінки тайтлу ризик прийнятний.
- *Redis недоступний у момент запису:* інвалідація не вдалася (WARNING у лозі). Якщо Redis *перезапустився*, кеш порожній (persistence вимкнено), і застарілих даних немає. Якщо була мережева «блимавка», застарілість обмежена TTL.

### 9.6. Метрики, продуктивність і відмови (п. 2.6)

#### Як видно джерело даних

| Засіб | Приклад |
|---|---|
| Заголовки відповіді | `X-Cache: HIT` · `X-Cache-Key: wt:v1:catalog:title:1` · `X-Process-Time-Ms: 1.2` · `X-Instance-ID: api-2` |
| Логи інстансу (`docker compose logs -f api-1`) | `INFO watchtrack.cache: MISS wt:v1:catalog:title:1 → DB 41.3 ms, stored with TTL 287s`<br/>`INFO watchtrack.cache: INVALIDATE wt:v1:catalog:title:1 bump wt:v1:catalog:list:ver … (title 1 updated)`<br/>`WARNING watchtrack.cache: Cache unavailable (GET: ConnectionError) → BYPASS, direct DB reads for 5s`<br/>HIT логуються на рівні DEBUG (`LOG_LEVEL=DEBUG`), щоб не засмічувати лог під навантаженням |
| Спільні лічильники | `GET /api/v1/lab/cache/stats`: lookups/hits/misses/hit_ratio по сутностях, кількість інвалідацій, пам'ять, політика витіснення, `evicted_keys` |

Перевірка вручну (через балансувальник):

```bash
# Mac (Terminal)
curl -s -X DELETE http://localhost:8000/api/v1/lab/cache          # холодний старт
for i in 1 2 3; do curl -s -o /dev/null -D - http://localhost:8000/api/v1/titles/1 | grep -iE "x-cache:|x-instance|x-process"; echo; done
```

```powershell
# Windows (PowerShell)
Invoke-RestMethod -Method Delete http://localhost:8000/api/v1/lab/cache
1..3 | ForEach-Object { $r = Invoke-WebRequest http://localhost:8000/api/v1/titles/1 -UseBasicParsing; "$($r.Headers['X-Cache'])  $($r.Headers['X-Instance-ID'])  $($r.Headers['X-Process-Time-Ms']) мс" }
```

Очікувано: `MISS api-1 ~40 мс`, `HIT api-2 ~1 мс`, `HIT api-3 ~1 мс`.

#### Результати: Cold vs Hot

> **Про цифри.** Отримано на тестовому стенді (Linux, 2 vCPU, PostgreSQL 16 і два Redis 7 нативно, без Docker) після `scripts.bulk_viewers`: 200 000 глядачів у тайтлу 1, як у популярного серіалу в «ніч прем'єри». На демо-даних (3 користувачі) холодний запит займає лише кілька мс. Абсолютні значення залежать від заліза, співвідношення — ні. Повторити й замінити своїми: `docker compose run --rm tester scripts.cache_demo --only latency`.

Одиночні запити, медіана з 30, час обробки на сервері (`X-Process-Time-Ms`) і повний час HTTP-запиту з боку клієнта:

| Ендпоінт | Cold (MISS), сервер | Hot (HIT), сервер | Прискорення | Cold, клієнт | Hot, клієнт |
|---|---|---|---|---|---|
| Сторінка тайтлу `/titles/1` | 41.1 мс | 1.2 мс | **×34.2** | 42.3 мс | 2.3 мс |
| Тренди за 7 днів `/trending?days=7&limit=10` | 81.1 мс | 1.5 мс | **×54.0** | 82.2 мс | 2.4 мс |
| Каталог з фільтром `/titles?type=series&sort=-year` | 3.8 мс | 1.2 мс | **×3.2** | 4.7 мс | 2.0 мс |
| Сезон `/titles/1/seasons/1` | 4.5 мс | 0.9 мс | **×5.0** | 5.4 мс | 1.6 мс |

Hot-запит коштує ~1 мс незалежно від обсягу даних: це один `GET` у Redis і десеріалізація JSON. Cold-запит росте з популярністю тайтлу. Найбільший виграш саме там, де найбільше даних і читань.

Під навантаженням (`cache_demo --only bench`: 32 з'єднання, 10 с, `GET /titles/1`, один інстанс):

| Режим | RPS | p50, мс | p95, мс | p99, мс | 5xx |
|---|---|---|---|---|---|
| Без кешу (`X-Cache-Bypass` → БД) | 54.7 | 576.1 | 856.5 | 1142.6 | 0 |
| З кешем (HIT → Redis) | **966.8** | **31.3** | **42.4** | **97.1** | 0 |

**×17.7 пропускної здатності, p95 нижчий у 20 разів.** Без кешу кожен запит рахує `AVG/COUNT` по 200 тис. рядків, і в БД утворюється черга. З кешем 99.99% запитів (`X-Cache: HIT=…, MISS=1`) до БД не доходять, і вузьким місцем стає CPU процесу Python, а не PostgreSQL. Це напряму відповідає висновку ЛР3 (8.7): наступна межа після масштабування — PostgreSQL. Кеш знімає з неї read-навантаження.

**Cache Stampede (перевірено):** кеш очищено, 60 паралельних запитів `GET /titles/2` на 3 інстанси → у логах **один** `MISS … → DB`, у відповідях 59 × `HIT` і 1 × `MISS`.

#### Fallback testing: відмова кешу

```bash
docker stop wt-cache                                         # аварійна зупинка Redis-кешу
docker compose run --rm tester scripts.cache_demo --only fallback
docker start wt-cache                                        # через ≤ 5 с знову MISS → HIT
```

| Сценарій | Поведінка |
|---|---|
| `docker stop wt-cache` | Усі читання → `200`, `X-Cache: BYPASS` (дані з PostgreSQL). Запис працює (інвалідація — WARNING у лозі). Вхід працює (сесії в `wt-redis`). `/health` → `200`, `"cache": "unavailable (direct DB reads)"`: вузли **не** виключаються з пулу HAProxy |
| `docker start wt-cache` | Health check (`PING` щосекунди) або перший запит після 5 с закриває circuit breaker → `MISS`, потім `HIT`. Кеш порожній, тож застарілих даних немає |
| `docker pause wt-cache` (завислий Redis) | Перший запит чекає таймаут 0.25 с, далі circuit breaker 5 с не чіпає Redis → `BYPASS` без затримок |
| `docker stop wt-redis` (сесії, ЛР2) | Кеш і каталог працюють (`HIT`), вхід → `503 state_store_unavailable`, `/health` → `degraded` |
| `docker stop wt-cache wt-redis` | Каталог працює з БД, вхід → `503` |

Ціна деградації: пропускна здатність падає до рівня «без кешу» (таблиця вище), але помилок немає. Для піку «ночі прем'єри» відмова кешу означала б різке навантаження на PostgreSQL (див. Cache Avalanche у 9.9). Тому в продакшні кеш дублюють (Redis Sentinel / Cluster), а не покладаються лише на fallback.

### 9.7. Оновлена архітектура з шаром розподіленого кешу

```mermaid
flowchart TB
    client(["👤 Клієнт — браузер / Postman / curl"])

    subgraph edge ["мережа edge — єдиний опублікований порт"]
        lb["<b>HAProxy 2.8</b> :8000<br/>RR · LeastConn · Weighted · IP Hash"]
    end

    subgraph backend ["мережа backend — internal: true"]
        subgraph pool ["Upstream-пул (stateless, однаковий образ)"]
            direction LR
            a1["api-1<br/>CacheClient"] ~~~ a2["api-2<br/>CacheClient"] ~~~ a3["api-3<br/>CacheClient"]
        end
        cache[("<b>Distributed Cache — wt-cache</b><br/>Redis 7 · без persistence<br/>maxmemory 64 MB · allkeys-lfu<br/>catalog:title / season / list<br/>stats:trending · TTL 60–600 с")]
        subgraph state ["Джерела правди / стан"]
            direction LR
            pg[("<b>PostgreSQL</b><br/>бізнес-дані")]
            redis[("<b>wt-redis</b><br/>сесії, ліміт входів<br/>AOF")]
        end
    end

    client -- "HTTP" --> lb --> pool
    pool -- "① GET ключа · HIT ≈ 1 мс" --> cache
    pool -- "② MISS / BYPASS: SQL" --> pg
    pool -. "③ запис: COMMIT → DEL ключів" .-> cache
    pool -- "сесії (кожен запит з токеном)" --> redis
```

Кеш — окремий шар *між* stateless-репліками і PostgreSQL, спільний для всіх реплік. Він не є джерелом правди: його можна очистити чи вимкнути без втрати даних.

PNG для звіту: `docs/lr4-distributed-cache.png` (ця схема) і `docs/lr4-sequence-cache-aside.png` (послідовність Cache-Aside з 9.3). C4-схеми розділу 5 (`docs/c4-container.png`, `docs/c4-component.png`) теж оновлено.

### 9.8. Теоретичні питання

**Cache Stampede / Thundering Herd.** Популярний ключ протух або його інвалідували, і в цю мить сотні запитів одночасно отримують MISS та всі разом ідуть у БД рахувати *те саме*. БД отримує сплеск важких запитів саме тоді, коли кеш мав би її захищати. «Thundering herd» — загальна назва ситуації, коли багато очікувачів прокидаються на одну подію. Захист у WatchTrack — **request coalescing через розподілений lock**: перший запит бере `SET key:lock NX PX 3000` і рахує, решта (на будь-якому інстансі) до 300 мс чекають готового значення. Перевірено: 60 одночасних → 1 запит у БД. Альтернативи: *probabilistic early expiration* (XFetch: значення перераховується трохи раніше TTL з імовірністю, що зростає ближче до кінця), *stale-while-revalidate* (віддаємо застаріле, поки один процес оновлює), фоновий прогрів популярних ключів.

**Cache Avalanche.** Масове одночасне зникнення кешу: (а) багато ключів покладено одночасно з однаковим TTL і вони одночасно протухають; (б) кеш-сервер упав або перезапустився порожнім. Навантаження з усіх ключів одразу падає на БД. У WatchTrack: **jitter ±10% TTL** розносить протухання в часі; різні TTL для різних типів даних; **circuit breaker** не дає кожному запиту чекати таймаут Redis; `maxconn` у HAProxy (ЛР3) обмежує одночасні запити на вузол і, відповідно, на БД. Від падіння самого кешу захищає реплікація Redis (Sentinel / Cluster) і прогрів після старту. Це наступний крок, у межах ЛР не реалізовано.

**Cache Penetration (додатково).** Запити до неіснуючих даних (`/titles/999999`) ніколи не потрапляють у кеш і завжди йдуть у БД. Зловмисник може перебирати id. Захист: кешувати «порожню» відповідь з коротким TTL (negative caching) або Bloom-фільтр існуючих id. Зараз 404 не кешуються свідомо, бо інакше після `POST /titles` новий тайтл був би «невидимим» до TTL. При потребі — negative cache з TTL 5–10 с + інвалідація при створенні.

**Стратегії витіснення (Eviction): LRU vs LFU.** Коли `maxmemory` вичерпано, Redis має щось видалити:
- **LRU (Least Recently Used)** — видаляє ключ, до якого найдовше не зверталися. Простий і добрий для «свіжість = цінність». Слабке місце: одноразовий прохід (бот обходить увесь каталог, експорт) «вимиває» популярні ключі, бо кожен просканований ключ стає «нещодавнім».
- **LFU (Least Frequently Used)** — видаляє ключ з найменшою частотою звернень. У Redis це логарифмічний лічильник 8 біт із загасанням у часі (`lfu-decay-time`), тож колись популярне поступово «остигає». Стійкий до сканувань.
- В обох випадках Redis не веде точних списків, а бере вибірку (`maxmemory-samples`, 5 ключів) і витісняє найгірший — апроксимація заради O(1).
- Інші політики: `volatile-*` (лише ключі з TTL), `volatile-ttl` (найближчий до протухання), `allkeys-random`, `noeviction` (помилка на запис — для сховищ стану, як наш `wt-redis`).
- **Наш вибір — `allkeys-lfu`:** навантаження WatchTrack різко нерівномірне (у «ніч прем'єри» один тайтл отримує більшість читань), а пошук і пагінація каталогу генерують багато одноразових ключів. LFU тримає гарячі сторінки тайтлів, а рідкісні комбінації фільтрів витісняє першими. Змінюється в `.env`: `CACHE_EVICTION_POLICY`.

**Expiration vs Invalidation.**

| | Expiration (протухання за TTL) | Invalidation (явна інвалідація) |
|---|---|---|
| Хто ініціює | час: Redis сам видаляє ключ після TTL | застосунок: операція запису видаляє ключ |
| Коли дані стають свіжими | не пізніше ніж через TTL після зміни | одразу після `COMMIT` |
| Консистентність | eventual, застарілість ≤ TTL | «read-your-writes»: наступне читання бачить зміну |
| Складність | мінімальна: не треба знати, хто що змінює | треба знати всі залежності ключа від таблиць (див. матрицю 9.5) |
| У WatchTrack | **тренди**: змінюються з кожною відміткою, хвилинна застарілість прийнятна | **сторінка тайтлу, сезон, каталог**: після правки чи оцінки користувач має одразу бачити результат |

Вони доповнюють одне одного: для тайтлу інвалідація дає свіжість, а TTL 300 с — страховку, якщо інвалідацію було пропущено. Ключ ніколи не живе вічно.

### 9.9. Сценарій демонстрації на захисті

```bash
docker compose up --build -d && docker compose ps           # wt-cache: healthy
docker compose run --rm tester scripts.bulk_viewers         # 200 тис. глядачів → помітна різниця cold/hot (≈5 с)

# 1. Hit / Miss (+ спільний кеш між інстансами)
docker compose run --rm tester scripts.cache_demo --only hitmiss
docker compose logs --tail 30 api-1 api-2                    # рядки watchtrack.cache: MISS … → DB 41 ms, stored with TTL …

# 2. Інвалідація: PATCH / оцінка / нова серія / DELETE → наступне читання MISS зі свіжими даними
docker compose run --rm tester scripts.cache_demo --only invalidation

# 3. Продуктивність: cold vs hot і навантаження з кешем / без
docker compose run --rm tester scripts.cache_demo --only latency
docker compose run --rm tester scripts.cache_demo --only bench

# 4. Fallback
docker stop wt-cache
docker compose run --rm tester scripts.cache_demo --only fallback   # усе 200, X-Cache: BYPASS
docker start wt-cache

# Метрики HIT/MISS з усіх інстансів (Windows PowerShell: curl.exe замість curl)
curl http://localhost:8000/api/v1/lab/cache/stats
```

Наприкінці можна прибрати синтетичних глядачів: `docker compose run --rm tester scripts.bulk_viewers --remove`.

## 10. ЛР5: Навантажувальне тестування та Performance Baseline

**Мета:** замінити суб'єктивне «працює швидко» кількісним профілем системи: Throughput, Latency p50/p95/p99, Error Rate по кожному ступеню навантаження. Знайти точку насичення й первинне вузьке місце, виміряти ефект масштабування (1 vs N) і кешу (cold vs warm), зафіксувати картку **System Performance Baseline**.

**Коротко, що зроблено:**
- директорія [`load-tests/`](load-tests/): три декларативні k6-сценарії (A — читання, B — запис, C — наскрізний workflow) і спільна бібліотека;
- кожен прогін: **warm-up → 10 → 25 → 50 → 100 → 200 VUs** (по 30 с), метрики окремо для кожного ступеня; паралельно щосекунди знімається стан PostgreSQL і пулу з'єднань;
- фіксовані **ліміти CPU/RAM** для кожного контейнера (специфікація середовища) і **окремий контейнер-генератор k6** зі своїм лімітом;
- [`load-tests/report.py`](load-tests/report.py) будує таблиці, графіки (`docs/lr5-*.svg`), визначає точку насичення та вузьке місце і вписує результати в розділ 10.6.

### 10.1. Інструмент і структура `load-tests/`

**k6** (Grafana k6 1.8, офіційний Docker-образ `grafana/k6`). Чому k6, а не Locust чи Gatling:
- сценарій — це JavaScript-код у репозиторії: відтворюваний і придатний для рев'ю. У Locust генератор на Python з GIL сам стає вузьким місцем при сотнях RPS на ядро. Gatling потребує JVM і Scala/Java DSL;
- з коробки є перцентилі, сценарії з різними **executor'ами** (закрита модель `constant-vus` і відкрита `constant-arrival-rate`, потрібна для теми Coordinated Omission), теги й submetrics для розбивки по ступенях;
- генератор написаний на Go: один контейнер з 2 CPU видає тисячі RPS, тож не обмежує вимірювання.

```
load-tests/
├── lib/common.js            # профіль навантаження, метрики по ступенях, моніторинг БД, зведення результатів
├── scenario-a-read.js       # Scenario A — Read-Intensive
├── scenario-b-write.js      # Scenario B — Write-Intensive
├── scenario-c-workflow.js   # Scenario C — Complex Workflow
├── report.py                # таблиці, SVG-графіки, картка Baseline → README, REPORT.md
├── REPORT.md                # повний звіт останнього прогону (генерується)
└── results/                 # <сценарій>-<мітка>.json — сирі результати кожного прогону
```

### 10.2. Сценарії навантаження (п. 2.1)

| Сценарій | Тип | Що робить одна ітерація | Ресурсний профіль |
|---|---|---|---|
| **A** `scenario-a-read.js` | Read-Intensive | 1 запит: 50% сторінка тайтлу (популярність за Ципфом — тайтл 1 «гарячий», як серіал прем'єри), 15% сезон, 20% каталог з фільтрами, 10% тренди, 5% пошук | Redis-кеш (ЛР4), CPU реплік API (HTTP + JSON), PostgreSQL лише при MISS і для пошуку |
| **B** `scenario-b-write.js` | Write-Intensive | 1 запис від імені свого користувача: 50% відмітити серію, 20% зняти відмітку, 25% оцінка/статус, 5% створити новий тайтл | транзакції PostgreSQL (fsync WAL на COMMIT), advisory-lock (user, title), пул з'єднань, інвалідація кешу |
| **C** `scenario-c-workflow.js` | Complex Workflow | 7 кроків «ночі прем'єри»: каталог → сторінка серіалу → мій прогрес → сезон → **відмітити наступну серію** → тренди → моя статистика (кожна 5-та) | усе разом: кеш, сесія в Redis на кожен запит, обчислення прогресу (COUNT), запис з блокуванням |

Тестові користувачі `lt5_u001…lt5_u200` створюються в `setup()` один раз і далі використовуються повторно. Кожен VU працює від свого користувача. Тайтли, створені сценарієм B (`lt5-…`), видаляє `teardown()`.

### 10.3. Контур тестування — Baseline Environment Specification (п. 2.2)

| Компонент | Кількість | Ліміт CPU / RAM (`.env`) | Конфігурація |
|---|---|---|---|
| API (FastAPI, Uvicorn) | 3 репліки (`api-1…3`), 1 процес кожна | **1.0 CPU / 512 MB** кожна (`API_CPUS`, `API_MEMORY`) | пул БД 10 + 10 overflow на репліку |
| HAProxy | 1 | 1.0 CPU / 256 MB | Least Connections, `maxconn 16` на вузол, черга 15 с (ЛР3) |
| PostgreSQL 16 | 1 | **2.0 CPU / 1 GB** (`DB_CPUS`, `DB_MEMORY`) | `max_connections=100`, `shared_buffers=128MB`, `work_mem=4MB` (явно в `command`) |
| Redis (сесії) | 1 | 0.5 CPU / 256 MB | AOF |
| Redis-кеш | 1 | 0.5 CPU / 256 MB | 64 MB, `allkeys-lfu`, TTL 60–600 с (ЛР4) |
| **k6 (генератор)** | 1 | **2.0 CPU / 1 GB** (`K6_CPUS`) | окремий контейнер у мережі `backend` |

Фактичні значення кожного прогону (ліміти cgroup, CPU/RAM VM Docker, версія та параметри PostgreSQL, стан кешу, кількість вузлів у пулі HAProxy) скрипт зчитує автоматично: `GET /api/v1/lab/env` і статистику HAProxy. Вони потрапляють у JSON результату й у звіт, тож специфікацію середовища не доводиться заповнювати вручну.

**Ізоляція генератора і системи, що тестується (п. 2.2.3):**
1. **Ліміти CPU/RAM на кожен контейнер.** Генератор (2 CPU) і SUT (3 × 1 CPU API + 2 CPU БД + …) не відбирають ресурси одне в одного, а 1 vs N реплік порівнюються чесно: кожна репліка має рівно 1 CPU.
2. **k6 ходить у балансувальник усередині мережі `backend`** (`http://lb:8080`), а не через `localhost:8000`. Port-forwarding Docker Desktop на Windows/Mac — це окремий проксі-процес, який додає затримку і сам стає вузьким місцем.
3. **Моніторинг легкий:** 1 запит на секунду до `/lab/db-stats`, в окремому сценарії й поза метриками навантаження.
4. **Обмеження, яке лишається:** усе працює на одному ПК, тож CPU хоста спільний. Ідеальна ізоляція — k6 на іншій машині: `k6 run -e BASE_URL=http://<IP>:8000 scenario-a-read.js`. Під час тесту дивись `docker stats`: якщо k6 упирається у свої 200% CPU, вимірювання некоректне.

### 10.4. Профіль навантаження: Warm-up і Staging Ramp-Up (п. 2.3)

```
 VUs
 200 ┤                                                    ┌────────┐
 100 ┤                                         ┌────────┐ │        │
  50 ┤                              ┌────────┐ │        │ │        │
  25 ┤                   ┌────────┐ │        │ │        │ │        │
  10 ┤        ┌────────┐ │        │ │        │ │        │ │        │
   5 ┤┌──────┐│        │ │        │ │        │ │        │ │        │
     └┴──────┴┴────────┴─┴────────┴─┴────────┴─┴────────┴─┴────────┴──→ час
      warm-up  ступінь 1   ступінь 2  ступінь 3  ступінь 4  ступінь 5
       20 с      30 с        30 с       30 с       30 с       30 с     (+3 с пауза між ступенями)
```

- **Warm-up** (5 VUs, 20 с, у результати не входить): відкриває пули з'єднань до PostgreSQL і Redis, заповнює Redis-кеш і page cache PostgreSQL, прогріває DNS-резолвер HAProxy, keep-alive з'єднання k6 і внутрішні кеші CPython (байткод, інтерновані рядки). Без нього перший ступінь показав би «холодний старт» замість стабільної роботи.
- **Ступені 10 → 25 → 50 → 100 → 200 VUs** — кожен окремий k6-сценарій (`load_vu0010` …), тож k6 рахує метрики для кожного ступеня окремо (submetrics), а не одне середнє за весь тест.
- **Think time** 0.1 с ±50% між ітераціями — пауза «користувача». Без неї навіть 10 VUs насичують систему, і ступені втрачають сенс. З нею пропонована інтенсивність ≈ VUs / (think + latency): 200 VUs ≈ до 2 000 запитів/с.
- **Відкрита модель** (`-e MODEL=open`): ступені задаються не кількістю користувачів, а **цільовим RPS** (50 → 100 → 200 → 400 → 800), незалежно від швидкості відповіді системи (див. Coordinated Omission, 10.9).
- Усе налаштовується через `-e`: `LEVELS=10,50,100,200,300`, `STAGE_DURATION=60s`, `THINK=0.2`, `WARMUP=30s`.

### 10.5. Метрики та методика аналізу (п. 2.4–2.5)

| Метрика | Звідки | Що показує |
|---|---|---|
| **Throughput (RPS)** | `http_reqs` ступеня / тривалість ступеня | скільки запитів система реально обслуговує |
| **Avg, p50, p95, p99** | `http_req_duration` ступеня (повний час запиту, від відправки до останнього байта) | середнє, медіана, «хвіст» розподілу |
| **Error Rate** | `http_req_failed`: 5xx, таймаути, обриви з'єднань (очікувані 404 у B не рахуються) | частка невдалих запитів |
| **Ефективність приросту** | (ΔRPS / RPS) / (ΔVUs / VUs) між сусідніми ступенями | 1.0 — RPS росте пропорційно навантаженню; → 0 — плато |
| Кеш HIT | заголовок `X-Cache` (ЛР4) | частка відповідей із Redis |
| БД: транзакцій/с, активних запитів, очікувань на lock, з'єднань | `/api/v1/lab/db-stats` (`pg_stat_database`, `pg_stat_activity`) раз на секунду | наскільки навантажена PostgreSQL |
| Пул БД max | `engine.pool.checkedout()` інстансу | чи вичерпано пул з'єднань (10 + 10) |

**Правила (зашиті в `report.py`):**
- **SLO:** p95 ≤ 500 мс і помилки < 1%. **Stable Throughput** — найбільший RPS серед ступенів, що тримають SLO.
- **Saturation Point** — перший ступінь, де ефективність приросту < 0.5 (RPS росте менш ніж наполовину від приросту навантаження) **і** p95 зріс ≥ 1.5× (з'явилися черги), або порушено SLO. Перша умова — «throughput перестає лінійно зростати», друга — «затримки починають різко зростати».
- **Primary Bottleneck** визначається за метриками на ступені насичення, у такому порядку перевірок: пул з'єднань зайнятий повністю → **Connection Pool Exhaustion**; з'єднань ≥ 90% `max_connections` → ліміт БД; ≥ 2 запити чекають на lock → **Lock Contention**; ≥ 4 активні запити в БД → **CPU/I-O PostgreSQL**; інакше (кеш відповідає, БД простоює) → **CPU реплік API**. Висновок підтверджується `docker stats` під час прогону (10.8, крок 4).

### 10.6. Результати

<!-- LR5-RESULTS:START -->
_Результати з'являться тут автоматично після прогонів (10.8) і команди `docker compose run --rm report`: середовище, таблиці по сценаріях і ступенях, графіки Throughput / Latency / Error Rate, Scaling і Caching Impact, картка System Performance Baseline._
<!-- LR5-RESULTS:END -->

### 10.7. Аналіз: як читати результати

**Середнє vs перцентилі.** Середнє ховає хвіст: 98 запитів по 5 мс і 2 по 2 000 мс дають середнє 45 мс, яке не описує жодного реального користувача. p50 — типовий досвід, p95/p99 — те, що бачить кожен 20-й/100-й запит. Користувач за одну сесію робить десятки запитів (сценарій C — 7 за ітерацію), тому з імовірністю 1 − 0.99⁷ ≈ 7% хоча б один із них буде «з хвоста p99». Хвіст важливіший, ніж здається.

**Чому p99 росте нелінійно, швидше за p50.**
1. **Теорія черг.** Час відгуку однієї черги ≈ S / (1 − ρ), де S — час обслуговування, ρ — завантаження. При ρ = 0.5 це 2S, при 0.9 — 10S, при 0.95 — 20S. Біля насичення невелике додаткове навантаження різко подовжує черги, і найбільше це видно на запитах, що потрапили в чергу останніми, тобто в хвості.
2. **Черга HAProxy:** `maxconn 16` на вузол (ЛР3). Понад 16 одночасних запитів чекають у балансувальнику. p50 ще обслуговується одразу, а p99 вже стоїть у черзі.
3. **Неоднорідні запити:** у міксі A 95% запитів — HIT з кешу (~1 мс), а пошук і MISS ідуть у БД (десятки мс). p99 визначає саме повільна гілка.
4. **Паузи виконання:** збирач сміття CPython (покоління 2) зупиняє процес на кілька мс, fsync WAL у PostgreSQL на COMMIT, очікування advisory-lock у B і C. Вони рідкісні, тож середнє майже не змінюють, а p99 — помітно (10.9).

**Точка насичення на графіках:** на `lr5-throughput.svg` — точка, після якої лінія RPS стає пологою. На `lr5-latency.svg` у тій самій точці p95/p99 різко йдуть угору (шкала логарифмічна, тож «злам» видно добре). Пунктир «насичення» ставить `report.py` за правилом з 10.5.

**Що очікувати від кожного сценарію (гіпотези, які прогін має підтвердити або спростувати):**

| Сценарій | Очікуване вузьке місце | Чим підтвердити |
|---|---|---|
| A (кеш теплий) | **CPU реплік API**: Redis і БД майже не навантажені, кожен Python-процес обмежений 1 CPU | HIT ≈ 95–99%, БД < 1 активного запиту, `docker stats`: `wt-api-*` ≈ 100% CPU |
| A (кеш вимкнено) | **PostgreSQL**: агрегати сторінки тайтлу на кожен запит (BN-3) | БД активних запитів росте, транзакцій/с у десятки разів більше, `wt-db` ≈ 200% CPU |
| B | **PostgreSQL / запис**: транзакції з fsync WAL, advisory-lock, потім пул з'єднань | `lock_waits` > 0, ріст активних запитів, пул наближається до 20 |
| C | найповільніший крок — прогрес і відмітка (COUNT по серіях + транзакція) | таблиця «по кроках» у звіті: `c3_progress`, `c5_watch` мають найбільший p95 |

**Масштабування.** Scalability Efficiency = RPS(N) / (N × RPS(1)). Менше 100% — через спільні ресурси (одна БД, один Redis, один HAProxy) і конкуренцію за CPU хоста (усе на одному ПК). Це закон Амдала: послідовна (спільна) частина обмежує прискорення. Коли наступна репліка перестає додавати RPS, межа вже не в API, а в спільному компоненті — висновок ЛР3 (8.7).

**Кеш.** У режимі «вимкнено» кожне читання — запит у PostgreSQL, і саме БД насичується першою. Холодний кеш відрізняється від теплого лише на першому ступені: кожен ключ промахується один раз, а далі живе TTL 60–600 с. Захист від stampede (ЛР4) не дає сотням VUs одночасно рахувати той самий ключ.

### 10.8. Як запустити (покроково)

```bash
# 0. Стек з лімітами ресурсів (ліміти в .env, зразок у .env.example)
docker compose up --build -d
docker compose ps                                           # усе healthy
docker compose run --rm tester scripts.lbctl algo leastconn # алгоритм з висновку ЛР3
docker compose run --rm tester scripts.bulk_viewers         # 200 тис. глядачів тайтлу 1 (з ЛР4), якщо ще не робив

# 1. Базова серія: три сценарії (~3.5 хв кожен)
docker compose run --rm k6 run scenario-a-read.js
docker compose run --rm k6 run scenario-b-write.js
docker compose run --rm k6 run scenario-c-workflow.js

# 2. Caching Impact (сценарій A): кеш вимкнено і холодний кеш (теплий = baseline з кроку 1)
docker compose run --rm k6 run -e CACHE=off scenario-a-read.js
docker compose run --rm k6 run -e FLUSH=1 -e WARMUP=0s -e LABEL=cache-cold scenario-a-read.js

# 3. Scaling Impact (сценарій A): 1 і 2 інстанси (3 = baseline)
docker compose run --rm tester scripts.lbctl disable api-2
docker compose run --rm tester scripts.lbctl disable api-3
docker compose run --rm k6 run -e LABEL=scale-1 scenario-a-read.js
docker compose run --rm tester scripts.lbctl enable api-2
docker compose run --rm k6 run -e LABEL=scale-2 scenario-a-read.js
docker compose run --rm tester scripts.lbctl enable api-3

# 4. (Під час будь-якого прогону, в іншому терміналі) — хто впирається в CPU
docker stats wt-lb wt-api-1 wt-api-2 wt-api-3 wt-db wt-cache wt-redis

# 5. (Додатково) відкрита модель — Coordinated Omission
docker compose run --rm k6 run -e MODEL=open -e LABEL=open scenario-a-read.js

# 6. Звіт: таблиці й графіки → README (розділ 10.6), load-tests/REPORT.md, docs/lr5-*.svg
docker compose run --rm report
```

Кожен прогін друкує таблицю по ступенях одразу в консоль і зберігає `load-tests/results/<сценарій>-<мітка>.json`. Повторний прогін з тією самою міткою перезаписує результат.

### 10.9. Теоретичні питання

**Saturation Point (точка насичення).** Рівень навантаження, після якого система не може обслуговувати більше запитів за секунду: пропускна здатність виходить на плато, а все додаткове навантаження йде в черги — у затримку, а згодом і в помилки (таймаути, `503` з черги HAProxy). До цієї точки ресурси мають запас, і RPS росте майже лінійно з навантаженням. Після неї система працює на 100% якогось ресурсу (CPU, з'єднання, диск, блокування), і цей ресурс — **первинне вузьке місце**. За законом Літтла (L = λ · W, кількість запитів у системі = пропускна здатність × час відгуку) при сталому λ кожен новий одночасний користувач лише збільшує W. Саме тому в закритій моделі за точкою насичення затримка росте пропорційно до VUs.

**Coordinated Omission («координаційна омана»).** Помилка вимірювання в **закритій моделі** (фіксовані VUs, наступний запит лише після відповіді на попередній). Коли система «зависає» на 2 с, VU весь цей час чекає й не надсилає запитів, які реальні користувачі надіслали б. Генератор узгоджується (coordinates) з повільною системою і «пропускає» (omits) саме ті вимірювання, що мали б погану затримку. Результат: p99 занижений, а RPS падає, ніби навантаження впало саме. У реальності ж користувачі не чекають один одного — нові запити приходять з тією самою інтенсивністю.
- *Як уникнути:* **відкрита модель** (`MODEL=open`, executor `constant-arrival-rate`). k6 запускає ітерації за розкладом незалежно від відповідей. Якщо система не встигає, зростає затримка і кількість одночасних VUs, а коли k6 вичерпує `maxVUs`, він рахує **`dropped_iterations`** — явний сигнал перевантаження замість тихого заниження.
- *У нашій методиці:* закрита модель потрібна для ступенів VUs (вимога завдання), тому вимірювання за точкою насичення частково страждають від coordinated omission. Відкрита модель (крок 5) дає справжню картину хвоста при заданому RPS.

**Вплив Garbage Collection і JIT на перцентилі.**
- **GC** — паузи на прибирання пам'яті. У CPython основний механізм — підрахунок посилань (без пауз), але циклічний збирач поколінь періодично зупиняє інтерпретатор на мілісекунди (покоління 2 — довше, пропорційно кількості об'єктів). Паузи рідкісні, тож середнє й p50 майже не змінюються, а запити, що потрапили на паузу, опиняються в p99. У JVM- і .NET-системах stop-the-world паузи можуть сягати сотень мс. Генератор k6 (Go) теж має GC, тому генератор потрібен з запасом CPU — інакше його паузи виглядатимуть як затримки системи.
- **JIT** — компіляція «гарячого» коду під час роботи. Перші тисячі запитів виконуються повільніше, доки JIT не оптимізує код (JVM, V8, PyPy). У CPython 3.13 експериментальний JIT вимкнено за замовчуванням, але схожий ефект «розігріву» дають кеші: байткод, пули з'єднань, page cache і JIT-компіляція важких запитів у PostgreSQL (`jit = on`). **Саме тому перед вимірюванням іде warm-up.** Без нього перший ступінь показав би завищені p95/p99 через ініціалізацію, а не через навантаження.

### 10.10. Сценарій демонстрації на захисті

```bash
# 1. Запуск у реальному часі (скорочено: ступені по 15 с) — таблиця з'являється наприкінці
docker compose run --rm k6 run -e STAGE_DURATION=15s -e LABEL=demo scenario-c-workflow.js
#    паралельно: docker stats … (хто впирається в CPU) і http://localhost:8404 (черги HAProxy)

# 2. Аналіз: відкрий docs/lr5-throughput.svg і docs/lr5-latency.svg — плато RPS і злам p95/p99 у точці насичення

# 3. Порівняльні режими: розділ 10.6 — таблиці Scaling Impact (1/2/3 інстанси) і Caching Impact (off/cold/warm)

# 4. Теорія: розділ 10.9
```

## 11. ЛР6: Реплікація баз даних та Read/Write Separation

**Мета:** зняти навантаження читання з єдиного вузла PostgreSQL (вузьке місце ЛР5 при вимкненому кеші). Для цього додано **репліку**, читання розділено із записом за рівнем консистентності, оброблено **replication lag** (Read-Your-Writes) і відмови вузлів БД (Primary Fallback, Read-Only Mode).

**Коротко, що зроблено:**
- топологія **Primary → Replica**: потокова (streaming) асинхронна реплікація WAL, окремий користувач `replicator`, фізичний слот `replica_1`, автоматичне клонування репліки при першому старті ([`docker/postgres/`](docker/postgres/));
- модуль [`app/db_routing.py`](app/db_routing.py): **два пули з'єднань** (primary і replica) і вибір вузла для кожного ендпоінта за класом консистентності; заголовки відповіді `X-DB-Node` і `X-DB-Route` показують, куди пішов запит;
- **Read-Your-Writes через перевірку LSN**: після запису позиція WAL користувача зберігається в Redis, а репліка обслуговує його читання лише тоді, коли вже відтворила цей запис;
- **відмови:** репліка впала → читання на primary; primary впав → **режим лише для читання** (записи `503 read_only_mode`, eventual-читання з репліки); `/health` показує стан обох вузлів;
- [`scripts/replication_demo.py`](scripts/replication_demo.py) демонструє реплікацію, lag, stale read, маршрутизацію і відмови; k6 (ЛР5) знімає навантаження окремо на primary і репліці, а звіт порівнює **Single Primary vs Primary + Replica** (11.8).

### 11.1. Топологія Primary / Replica (п. 2.1)

| Вузол | Контейнер | Роль | Ключові параметри |
|---|---|---|---|
| **Primary** | `wt-db` | усі записи + strong-читання | `wal_level=replica`, `max_wal_senders=10`, `max_replication_slots=10`, `max_slot_wal_keep_size=1GB`, `hba_file` з дозволом `replication` |
| **Replica** (hot standby) | `wt-db-replica` | read-only читання | `hot_standby=on`, `hot_standby_feedback=on`, `primary_conninfo`, `primary_slot_name=replica_1`, файл `standby.signal` |

Як це працює:
1. **WAL (Write-Ahead Log)** — журнал змін, у який primary записує *кожну* зміну ще до зміни самих даних. Репліка отримує той самий журнал і відтворює його, тому стає байт-у-байт копією primary.
2. **Користувач реплікації** `replicator` (`LOGIN REPLICATION`) має право лише читати потік WAL, а не таблиці. Доступ відкриває рядок у [`docker/postgres/pg_hba.conf`](docker/postgres/pg_hba.conf): `host replication replicator all scram-sha-256`.
3. **Слот реплікації** `replica_1` — primary пам'ятає, до якого місця репліка отримала журнал, і не видаляє WAL, поки вона його не забере. Тому після `docker stop wt-db-replica` і `start` репліка доганяє primary, а не клонується наново. `max_slot_wal_keep_size=1GB` захищає диск primary, якщо репліка «зникла» назавжди.
4. **Перший старт репліки** ([`replica-entrypoint.sh`](docker/postgres/replica-entrypoint.sh)): чекає на primary → ідемпотентно створює користувача й слот → `pg_basebackup -X stream` (повна копія даних) → прописує `primary_conninfo` і `standby.signal`. Повторні старти пропускають клонування.
5. **`hot_standby_feedback=on`**: репліка повідомляє primary, які рядки ще читають її запити. Без цього VACUUM на primary міг би видалити ці рядки й аварійно перервати довгий звіт на репліці («canceling statement due to conflict with recovery»).

Перевірка: `docker compose run --rm tester scripts.replication_demo --only topology` — `pg_stat_replication` на primary (`state=streaming`, `sync_state=async`, LSN-и, відставання) і `pg_is_in_recovery()=true`, `transaction_read_only=on` на репліці. Спроба `INSERT` напряму в репліку → `cannot execute INSERT in a read-only transaction`.

### 11.2. Read/Write Separation у коді (п. 2.2)

[`app/database.py`](app/database.py) створює два async-engine: `engine` (primary, `DATABASE_URL`) і `replica_engine` (`REPLICA_URL`). Обидва мають `connect_timeout` 2 с, щоб упалий вузол не тримав запит. [`app/db_routing.py`](app/db_routing.py) надає FastAPI-залежності: кожен ендпоінт **оголошує, яка консистентність йому потрібна**, а не який вузол — вузол обирає маршрутизатор.

```python
# app/routers/me.py — кожен ендпоінт оголошує потрібну консистентність, а не вузол
@router.put("/titles/{title_id}", ...)
async def upsert_my_title(title_id: int, data: UserTitleUpsert, auth: Auth, db: MeWriteSession, ...):
    ...   # WRITE → лише primary; після COMMIT запам'ятовується LSN користувача

@router.get("/titles", ...)
async def my_titles(..., db: ReadYourWritesSession):
    ...   # репліка, якщо вона вже відтворила мій останній запис; інакше primary
```

```python
# app/db_routing.py — порядок вузлів для кожного класу
def _plan(consistency):
    if consistency in (Consistency.WRITE, Consistency.STRONG):
        return [("primary", consistency.value)]
    if consistency is Consistency.PRIMARY_PREFERRED:
        return [("primary", "primary-preferred"), ("replica", "primary-down:read-only")]
    # EVENTUAL і READ_YOUR_WRITES: спершу репліка, потім primary (Primary Fallback)
    return [("replica", consistency.value), ("primary", "replica-down:fallback")]
```

`open_session()` іде по плану. Для кожного вузла він одразу бере з'єднання (`eager`): якщо вузол не відповідає, спрацьовує **circuit breaker** цього вузла (`NodeBreaker`, 5 с не пробуємо), і запит прозоро переходить на наступний вузол ще до виконання SQL. Якщо `READ_FROM_REPLICA=false` або `REPLICA_URL` не задано, усе йде на primary (`X-DB-Route: single-primary`) — так знімається порівняльна топологія.

```bash
curl -si http://localhost:8000/api/v1/trending | grep -i x-db       # X-DB-Node: replica   X-DB-Route: eventual
curl -si -X POST http://localhost:8000/api/v1/auth/login -H "Content-Type: application/json" \
     -d '{"username":"alex","password":"watchtrack"}' | grep -i x-db   # X-DB-Node: primary   X-DB-Route: strong
```

### 11.3. Класифікація запитів: Eventual vs Strict

| Клас | Ендпоінти | Вузол (→ запасний) | Чому так |
|---|---|---|---|
| **WRITE** | усі `POST`/`PUT`/`PATCH`/`DELETE` | primary (→ `503 read_only_mode`) | писати можна лише в primary; репліка read-only |
| **STRONG** (strict) | `POST /auth/login`, `GET /auth/me` | primary (→ `503`) | хеш пароля і користувач щойно після реєстрації мають бути точними; застарілі дані тут = помилка безпеки |
| **READ_YOUR_WRITES** | `GET /me/titles`, `/me/titles/{id}/progress`, `/me/stats` | replica, якщо вона вже має останній запис користувача, інакше primary | користувач щойно поставив оцінку і **мусить** її побачити; чужі зміни можуть запізнитися |
| **EVENTUAL** | `GET /users/{id}`, `/users/{id}/stats`, `/users/{id}/titles…`, `/trending` | replica (→ primary) | публічні профілі, аналітика, тренди: відставання на соті мілісекунд непомітне |
| **PRIMARY_PREFERRED** | каталог `GET /titles`, `/titles/{id}`, `/titles/{id}/seasons/{n}` (заповнення кешу ЛР4) | primary (→ replica) | див. нижче |

**Чому каталог через кеш читає з primary.** Після зміни тайтлу ЛР4 видаляє ключ кешу (`COMMIT → DEL`). Перший наступний запит — MISS, і він заповнює кеш. Якби цей MISS прочитав з репліки, що ще не відтворила зміну, у кеш потрапила б **стара версія на весь TTL** (до 10 хв) — замість 100 мс lag ми отримали б 10 хв неактуальних даних. Тому заповнення кешу йде з primary. Навантаження від цього мале: при теплому кеші до БД доходить лише частка запитів. З `X-Cache-Bypass: 1` або коли кеш недоступний, каталог читається як EVENTUAL — з репліки, бо в кеш нічого не записується.

### 11.4. Replication Lag і Stale Read (п. 2.3)

Реплікація **асинхронна**: primary підтверджує `COMMIT`, не чекаючи репліку. У нормі відставання — одиниці мілісекунд (у демо: запис з'являється на репліці через ~5 мс). Щоб показати ефект стабільно, `PUT /api/v1/lab/replication/delay?ms=3000` штучно затримує застосування WAL на репліці (`recovery_min_apply_delay` через `ALTER SYSTEM` + `pg_reload_conf()`, без перезапуску).

```bash
docker compose run --rm tester scripts.replication_demo --only stale
```

| Крок | Запит | Вузол | Результат |
|---|---|---|---|
| 1 | `PUT /me/titles/2` rating 5 → 10 (maria) | primary · `write` | записано; LSN запису → Redis |
| 2 | `GET /users/2/titles` (публічний, eventual) | replica · `eventual` | **stale read: rating 5** |
| 3 | `GET /me/titles` (сама maria) | primary · `read-your-writes:replica-behind-40B` | **rating 10** — репліка відстає, читання пішло на primary |
| 4 | через 3.6 с: `GET /users/2/titles` | replica · `eventual` | 10 — репліка наздогнала |
| 5 | через 3.6 с: `GET /me/titles` | replica · `read-your-writes:replica-caught-up` | знову з репліки |

Lag видно в `GET /api/v1/lab/replication` (LSN primary, `replay_lag`, байти відставання) і в `/lab/db-stats` (`replication_lag_ms`), який k6 опитує під час навантажувальних тестів.

### 11.5. Read-After-Write Consistency: перевірка LSN (п. 2.4)

Завдання пропонує три стратегії. Обрано **LSN verification**, бо вона точна: репліка використовується одразу, щойно вона справді має запис, а не «через N секунд про всяк випадок».

| Стратегія | Як | Де в нас |
|---|---|---|
| Explicit Primary | ендпоінт завжди читає з primary | `STRONG`: `/auth/*` |
| Sticky Routing | N секунд після запису всі читання користувача йдуть на primary | не обрано: або зайві читання на primary, або stale, якщо lag > N |
| **LSN verification** | читання з репліки лише якщо `replay_lsn(replica) ≥ LSN останнього запису користувача` | `READ_YOUR_WRITES`: `/me/*` |

Механізм:
1. Запит класу WRITE відкриває сесію на primary; подія SQLAlchemy `after_commit` позначає, що запис відбувся.
2. Middleware після відповіді бере `pg_current_wal_lsn()` primary і записує його в Redis: `rw:lsn:user:<id>` з TTL 30 с (`READ_YOUR_WRITES_TTL_SECONDS`). LSN — позиція в журналі WAL, тобто «номер версії» бази. Маркер у Redis, а не в пам'яті процесу, тому працює між інстансами (stateless, ЛР2): записав через api-1, читаєш через api-3.
3. Читання класу READ_YOUR_WRITES: немає маркера → репліка; є маркер → `SELECT pg_last_wal_replay_lsn()` на репліці. Якщо репліка вже відтворила цю позицію — читаємо з неї (`replica-caught-up`), якщо ні — з primary (`replica-behind-<N>B`).
4. Через 30 с маркер зникає: за цей час асинхронна репліка гарантовано наздоганяє.

Ціна — один дешевий запит до Redis і один до репліки для користувача, який нещодавно писав. Інші користувачі не платять нічого.

### 11.6. Сценарії відмов (п. 2.5)

| Відмова | Як виявляється | Поведінка | `/health` |
|---|---|---|---|
| **Replica впала** | помилка з'єднання (timeout 2 с) → breaker репліки; HAProxy щосекунди викликає `/health`, тому інстанси дізнаються за ~1 с | **Primary Fallback**: усі читання на primary (`X-DB-Route: replica-down:fallback`), записи працюють | `200 degraded` |
| **Primary впав** | те саме для primary | **Read-Only Mode**: записи → `503 read_only_mode` + `Retry-After: 5`; eventual-читання і каталог — з репліки (і з кешу ЛР4); `/auth/login` → `503` (strong); `/me/*` — з репліки, якщо вона має останній запис користувача | `200 read-only` |
| Обидва вузли | | `503 database_unavailable` | `503 down` → HAProxy знімає вузол |
| Вузол повернувся | breaker пропускає пробний запит через 5 с або `/health` бачить вузол раніше | автоматичне відновлення без перезапуску API | `200 ok` |

`/health` повертає 200, поки працює **хоча б один** вузол БД. Інстанс у режимі read-only все ще корисний, тож HAProxy не повинен його знімати.

**Чому primary не підміняється репліком автоматично (failover).** Автоматичне підвищення репліки без арбітра на 2 вузлах — прямий шлях до **split-brain** (11.10). Тому система свідомо обирає **консистентність для записів**: краще відмовити в записі на час аварії, ніж отримати дві «головні» бази з різними даними. Ручне підвищення: `docker compose exec db-replica pg_ctl promote` (після цього стару primary потрібно пересинхронізувати з нової). Автоматичний failover — Patroni + etcd (Raft), 3+ вузли.

```bash
docker stop wt-db-replica
docker compose run --rm tester scripts.replication_demo --only replica-down
docker start wt-db-replica

docker stop wt-db
docker compose run --rm tester scripts.replication_demo --only primary-down
docker start wt-db
```

### 11.7. Оновлена архітектура (п. 2.7)

```mermaid
flowchart TB
    client(["👤 Клієнт"])
    lb["<b>HAProxy 2.8</b> :8000<br/>health check /health щосекунди"]

    subgraph pool ["Upstream-пул (stateless)"]
        direction LR
        a1["api-1"] ~~~ a2["api-2"] ~~~ a3["api-3"]
    end

    subgraph router ["db_routing у кожному інстансі"]
        direction LR
        w["WRITE · STRONG"] ~~~ ryw["READ_YOUR_WRITES<br/>звірка LSN"] ~~~ ev["EVENTUAL"] ~~~ pp["PRIMARY_PREFERRED<br/>(заповнення кешу)"]
    end

    cache[("<b>wt-cache</b><br/>Redis · Cache-Aside (ЛР4)")]
    redis[("<b>wt-redis</b><br/>сесії · rw:lsn:user:&lt;id&gt; (ЛР6)")]
    primary[("<b>PRIMARY wt-db</b><br/>PostgreSQL 16 · read-write<br/>wal_level=replica")]
    replica[("<b>REPLICA wt-db-replica</b><br/>hot standby · read-only")]

    client --> lb --> pool --> router
    w -- "INSERT / UPDATE / DELETE, login" --> primary
    pp -- "MISS кешу" --> primary
    ryw -- "репліка відстає" --> primary
    ryw -- "репліка має мій запис" --> replica
    ev -- "SELECT" --> replica
    ev -. "Primary Fallback" .-> primary
    pp -. "primary down: read-only" .-> replica
    primary == "потокова реплікація WAL (async)<br/>слот replica_1 · користувач replicator" ==> replica
    pool -- "сесії, маркер LSN" --> redis
    pool -- "GET / SET / DEL" --> cache
```

Суцільні стрілки — нормальна робота, пунктирні — шляхи під час відмови вузла, подвійна — потік WAL.

### 11.8. Порівняння продуктивності: Single Primary vs Primary + Replica (п. 2.6)

Ті самі k6-сценарії ЛР5, та сама серія ступенів (10 → 200 VUs), різниця лише в топології. Сценарій A запускається **без кешу** (`CACHE=off`), інакше читання не доходять до БД і порівнювати нема що. Сценарій C — змішаний (запис + читання) з кешем. Монітор k6 тепер щосекунди знімає окремо транзакції на primary і на репліці та lag реплікації.

```bash
# 0. Стек з реплікою (ЛР6, значення за замовчуванням)
docker compose up --build -d
docker compose ps                                  # db, db-replica, api-1..3: healthy

# 1. Primary + Replica
docker compose run --rm k6 run -e CACHE=off -e LABEL=rw-replica scenario-a-read.js
docker compose run --rm k6 run -e LABEL=rw-replica scenario-c-workflow.js

# 2. Single Primary: у .env постав READ_FROM_REPLICA=false і перестворити API
docker compose up -d api-1 api-2 api-3
docker compose run --rm k6 run -e CACHE=off -e LABEL=rw-single scenario-a-read.js
docker compose run --rm k6 run -e LABEL=rw-single scenario-c-workflow.js

# 3. Повернути READ_FROM_REPLICA=true у .env, docker compose up -d api-1 api-2 api-3

# 4. Звіт: таблиці + docs/lr6-read-scaling-*.svg → нижче (11.8) і в load-tests/REPORT.md
docker compose run --rm report
```

Що дивитися в таблиці: **Stable Throughput** і точку насичення (росте, якщо вузьким місцем були читання на БД), p95/p99 на високих ступенях, **транзакції primary** (мають помітно впасти: читання пішли на репліку) і **lag реплікації** під навантаженням.

Як інтерпретувати результат чесно: обидва контейнери БД працюють на одному ноутбуці й ділять його CPU (ліміти `DB_CPUS` і `REPLICA_CPUS`). Якщо в ЛР5 вузьким місцем були інстанси API, а не PostgreSQL, RPS майже не зміниться — зате primary отримає запас для записів. Це теж результат, і його треба пояснити, а не приховувати.

<!-- LR6-RESULTS:START -->
_Ще немає пари прогонів `rw-single` / `rw-replica`. Порядок — вище, потім `docker compose run --rm report`._
<!-- LR6-RESULTS:END -->

### 11.9. Експеримент: синхронна реплікація

```bash
# .env: PG_SYNCHRONOUS_STANDBY_NAMES=replica_1   →   docker compose up -d db
docker compose run --rm tester scripts.replication_demo --only topology     # sync_state=sync
docker stop wt-db-replica   # тепер будь-який запис ЧЕКАЄ на репліку: COMMIT зависає — ціна RPO=0
docker start wt-db-replica  # записи продовжуються
# Повернути: PG_SYNCHRONOUS_STANDBY_NAMES= (порожньо) → docker compose up -d db
```

Це наочно показує компроміс CAP/PACELC: синхронний режим не втрачає підтверджених записів, але доступність записів тепер залежить від репліки.

### 11.10. Теоретичні питання

**Синхронна, асинхронна і напівсинхронна реплікація.**

| Режим | Коли primary відповідає «COMMIT OK» | Плюси | Мінуси |
|---|---|---|---|
| **Асинхронна** (у нас) | щойно WAL записано на диск primary | мінімальна затримка запису; primary не залежить від репліки | **replication lag** → stale reads; при аварії primary втрачаються останні транзакції (RPO > 0) |
| **Синхронна** | коли репліка підтвердила отримання (`synchronous_commit=on`) або навіть застосування (`remote_apply`) | жодної втрати підтвердженого запису (RPO = 0); з `remote_apply` читання з репліки не застарілі | + мережевий RTT до кожного COMMIT; якщо репліка недоступна — **записи блокуються** (11.9) |
| **Напівсинхронна** | коли *хоча б одна* репліка *отримала* подію (ще не застосувала); після таймауту — перехід в асинхронний режим (MySQL semi-sync) | компроміс: дані є щонайменше на двох вузлах, а запис не зависає назавжди | під час таймауту гарантія зникає; у PostgreSQL аналоги — `synchronous_commit=remote_write` і кворум `ANY 1 (r1, r2)` |

**Split-Brain.** Ситуація, коли **два вузли одночасно вважають себе primary** і обидва приймають записи. Найчастіше це мережевий розрив: репліка не бачить primary, її підвищують, а стара primary жива й далі обслуговує частину клієнтів. Дані розходяться, і злити їх без втрат зазвичай неможливо. Як запобігають:
- **кворум / консенсус**: primary — лише той, кого підтримує більшість вузлів (тому потрібно 3+ вузли або witness);
- **fencing / STONITH** («Shoot The Other Node In The Head»): перед підвищенням нової primary стару примусово ізолюють (вимикають, відрізають від мережі чи сховища);
- **lease (оренда лідерства)**: primary працює, лише поки продовжує оренду в арбітрі (etcd/Consul);
- **у нашій системі** split-brain неможливий за побудовою: репліка ніколи не підвищується автоматично, а при втраті primary система переходить у read-only. Ціна — ручний failover і довший RTO.

**CAP-теорема.** У розподіленій системі при **мережевому розриві (P)** доводиться обирати між **консистентністю (C)** — кожне читання бачить останній запис або отримує помилку — і **доступністю (A)** — кожен запит отримує не-помилкову відповідь. Без розриву можна мати обидві. У нас вибір зроблено **для кожної операції окремо**:
- записи і `STRONG`-читання — **CP**: немає primary → `503`, але ніколи не неправильні дані;
- `EVENTUAL`-читання — **AP**: при розриві з primary репліка відповідає, хоч і, можливо, застарілими даними.

**PACELC.** Розширення CAP: **if P** — обираємо **A або C**; **Else** (мережа в нормі) — обираємо **Latency або Consistency**. Навіть без аварій синхронна реплікація додає затримку, а асинхронна — неконсистентність. Наша система:
- `EVENTUAL` — **PA/EL**: доступність при розриві, низька затримка і стале читання в нормі;
- `WRITE`/`STRONG` — **PC/EC**: лише primary;
- `READ_YOUR_WRITES` — посередині: консистентно для автора, eventual для решти; трохи затримки (перевірка LSN) лише після власних записів.

**Raft і консенсус.** Raft — алгоритм, за яким кілька вузлів погоджуються щодо одного журналу операцій навіть при відмові частини з них.
- **Обрання лідера:** час поділено на **терміни (terms)**. Фоловер, який не чує heartbeat лідера протягом випадкового таймауту, стає кандидатом, збільшує term і просить голоси. Лідером стає той, хто отримав **більшість** (кожен вузол голосує раз за term і лише за кандидата з не менш актуальним журналом).
- **Реплікація журналу:** клієнт пише лише лідеру; лідер додає запис і розсилає `AppendEntries`; запис вважається **закоміченим**, коли його зберегла більшість.
- **Безпека:** дві різні більшості завжди перетинаються, тому двох лідерів в одному term не буває (немає split-brain), а закомічений запис не губиться.
- **Відмовостійкість:** `2f + 1` вузлів витримують відмову `f` (3 вузли → 1, 5 → 2). Тому 2 вузли без арбітра не можуть безпечно обрати лідера.
- **Де використовується:** etcd і Consul (на них Patroni зберігає «хто primary» для PostgreSQL), CockroachDB, TiKV, Kafka KRaft. Сам PostgreSQL Raft не використовує: його реплікація — однонаправлений потік WAL від одного primary, тому автоматичний failover дає зовнішній менеджер.

### 11.11. Сценарій демонстрації на захисті

```bash
# 0. Стек: docker compose up --build -d ; docker compose ps  → db і db-replica healthy

# 1. Топологія + реплікація + stale read + RYW + маршрутизація (усе одразу, ~10 с)
docker compose run --rm tester scripts.replication_demo

# 2. Маршрутизація наживо: заголовки X-DB-Node / X-DB-Route
curl -si http://localhost:8000/api/v1/trending | grep -i x-db
curl -si http://localhost:8000/api/v1/users/1/titles | grep -i x-db

# 3. Відмова репліки → Primary Fallback
docker stop wt-db-replica
docker compose run --rm tester scripts.replication_demo --only replica-down
docker start wt-db-replica

# 4. Відмова primary → Read-Only Mode
docker stop wt-db
docker compose run --rm tester scripts.replication_demo --only primary-down
docker start wt-db

# 5. Порівняння продуктивності: таблиці й графіки в 11.8 (docs/lr6-read-scaling-*.svg)
# 6. Теорія: 11.10
```

---

## 12. Структура репозиторію

```
Watchtrack/
├── app/
│   ├── main.py              # FastAPI-застосунок, middleware (X-Instance-ID), підключення роутерів
│   ├── config.py            # незмінні налаштування зі змінних середовища (INSTANCE_ID, REDIS_URL, TTL…)
│   ├── database.py          # async engine'и: primary і replica (ЛР6), пули з'єднань
│   ├── db_routing.py        # Read/Write Separation: класи консистентності, LSN (RYW), fallback (ЛР6)
│   ├── redis_client.py      # клієнт Redis (ЛР2)
│   ├── cache.py             # розподілений кеш: Cache-Aside, ключі, TTL, інвалідація, fallback (ЛР4)
│   ├── security.py          # scrypt-хеш паролів, токени сесій (ЛР2)
│   ├── models.py            # ORM-моделі (6 сутностей)
│   ├── schemas.py           # Pydantic-схеми: валідація і відповіді
│   ├── errors.py            # доменні винятки, єдиний формат помилок (401/429/503 — ЛР2)
│   ├── routers/
│   │   ├── common.py        #   спільні залежності, зокрема Auth (сесія з Redis)
│   │   ├── auth.py          #   /auth/login, /auth/logout, /auth/me (ЛР2)
│   │   ├── me.py            #   /me/* — трекінг через сесію (ЛР2)
│   │   ├── health.py        #   /health (readiness), /health/live (liveness)
│   │   ├── lab.py           #   синтетичне навантаження (ЛР3), кеш (ЛР4), метрики БД (ЛР5), реплікація (ЛР6)
│   │   ├── users.py
│   │   ├── titles.py        #   каталог і тренди
│   │   └── tracking.py      #   /users/{id}/* (ЛР1)
│   └── services/
│       ├── auth.py          #   вхід і ліміт невдалих спроб (ЛР2)
│       ├── sessions.py      #   сховище сесій у Redis (ЛР2)
│       ├── users.py
│       ├── titles.py        #   каталог + кешовані читання й інвалідація (ЛР4)
│       ├── tracking.py      #   трекінг + інвалідація сторінки тайтлу (ЛР4)
│       └── stats.py         #   статистика, тренди + кеш у Redis
├── alembic/versions/        # 0001 — схема, 0002 — password_hash (ЛР2)
├── scripts/
│   ├── seed.py              # демо-дані
│   ├── state_audit.py       # аудит стану в коді (ЛР2)
│   ├── consistency_check.py # cross-instance consistency (ЛР2)
│   ├── resilience_test.py   # падіння інстансу (ЛР2)
│   ├── httpclient.py        # HTTP-клієнт для скриптів (stdlib)
│   ├── loadtest.py          # навантажувальний тест: RPS, p50–p99, розподіл по інстансах (ЛР3)
│   ├── lbctl.py             # керування HAProxy через Runtime API (ЛР3)
│   ├── lb_experiments.py    # експерименти з алгоритмами й масштабуванням → таблиці (ЛР3)
│   ├── cache_demo.py        # демонстрація кешу: HIT/MISS, Cold vs Hot, інвалідація, fallback (ЛР4)
│   ├── bulk_viewers.py      # 200 тис. синтетичних глядачів для вимірювань (ЛР4)
│   └── replication_demo.py  # реплікація, lag, stale read vs RYW, маршрутизація, відмови (ЛР6)
├── load-tests/              # ЛР5: k6-сценарії A/B/C, lib/common.js, report.py, results/*.json, REPORT.md
├── docker/
│   ├── entrypoint.sh        # режими migrate / api
│   ├── haproxy/             # балансувальник: Dockerfile, haproxy.cfg, algo.map (ЛР3)
│   └── postgres/            # pg_hba.conf і replica-entrypoint.sh — реплікація (ЛР6)
├── docs/
│   ├── *.png, lr5-*.svg     # архітектурні схеми (lr4-*.png — ЛР4), графіки навантажувальних тестів (ЛР5, lr6-* — ЛР6)
│   └── postman/             # Postman-колекція ЛР2
├── Dockerfile
├── docker-compose.yml       # db + db-replica (ЛР6), redis, cache (ЛР4), migrate, api-1..3 (+api-4), lb, tester, k6 і report (ЛР5); ліміти CPU/RAM
├── docker-compose.debug.yml # прямі порти реплік, БД, Redis і кешу — лише для розробки
├── .env.example
├── requirements.txt / requirements-dev.txt
└── pyproject.toml           # конфігурація ruff (стиль коду)
```

---

## 13. Розподіл відповідальності (RACI)

Проєкт виконується одноосібно: R — Responsible (виконує), A — Accountable (відповідає за результат).

| Модуль / артефакт | Файли | Фрацовір Назар |
|---|---|---|
| Доменний аналіз, модель даних | `app/models.py`, ER-діаграма | R, A |
| Міграції БД | `alembic/` | R, A |
| Специфікація та реалізація API | `app/routers/`, `app/schemas.py` | R, A |
| Бізнес-логіка трекінгу | `app/services/tracking.py` | R, A |
| Каталог і аналітика | `app/services/titles.py`, `app/services/stats.py` | R, A |
| Обробка помилок і валідація | `app/errors.py`, `app/schemas.py` | R, A |
| Контейнеризація | `Dockerfile`, `docker-compose.yml`, `docker/` | R, A |
| Архітектурні схеми | розділи 5 і 7.6 | R, A |
| Bottleneck Analysis | розділ 6 | R, A |
| **ЛР2:** аудит стану | `scripts/state_audit.py`, розділ 7.1 | R, A |
| **ЛР2:** сесії, кеш, лічильники в Redis | `app/services/sessions.py`, `auth.py`, `stats.py`, `app/routers/auth.py`, `me.py` | R, A |
| **ЛР2:** мульти-інстансне розгортання | `docker-compose.yml`, `docker/entrypoint.sh` | R, A |
| **ЛР2:** тести консистентності й відмовостійкості | `scripts/consistency_check.py`, `scripts/resilience_test.py`, `docs/postman/` | R, A |
| **ЛР3:** балансувальник, алгоритми, health check'и | `docker/haproxy/`, `app/routers/health.py` | R, A |
| **ЛР3:** інкапсуляція мереж, пул реплік | `docker-compose.yml`, `docker-compose.debug.yml` | R, A |
| **ЛР3:** експерименти та аналіз | `scripts/loadtest.py`, `scripts/lbctl.py`, `scripts/lb_experiments.py`, `app/routers/lab.py`, розділ 8 | R, A |
| **ЛР4:** шар кешу, ключі, TTL, fallback | `app/cache.py`, `app/config.py`, `docker-compose.yml` (`cache`) | R, A |
| **ЛР4:** кешовані читання та інвалідація | `app/services/titles.py`, `tracking.py`, `stats.py`, `app/routers/titles.py` | R, A |
| **ЛР4:** вимірювання та демонстрація | `scripts/cache_demo.py`, `scripts/bulk_viewers.py`, розділ 9 | R, A |
| **ЛР5:** сценарії навантаження (k6) | `load-tests/scenario-*.js`, `load-tests/lib/common.js` | R, A |
| **ЛР5:** контур тестування, ліміти ресурсів | `docker-compose.yml`, `.env.example`, `app/routers/lab.py` (`/lab/env`, `/lab/db-stats`) | R, A |
| **ЛР5:** аналіз, звіт, Performance Baseline | `load-tests/report.py`, `load-tests/REPORT.md`, розділ 10 | R, A |
| **ЛР6:** топологія Primary/Replica, WAL streaming | `docker-compose.yml`, `docker/postgres/` | R, A |
| **ЛР6:** Read/Write Separation, RYW (LSN), fallback, read-only | `app/db_routing.py`, `app/database.py`, `app/routers/*`, `app/routers/health.py` | R, A |
| **ЛР6:** демонстрація, порівняння топологій, звіт | `scripts/replication_demo.py`, `app/routers/lab.py`, `load-tests/report.py`, розділ 11 | R, A |

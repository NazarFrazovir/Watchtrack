# WatchTrack — трекер фільмів і серіалів

Курс «Інженерія високонавантажених систем». Один проєкт на всі лабораторні роботи.

| ЛР | Тема | Де в README |
|---|---|---|
| 1 | System Design та базовий прототип | розділи 2–6 |
| 2 | Stateless-архітектура та винесення стану | **розділ 7**, оновлені 1, 3, 5 |

WatchTrack — вебсервіс, де користувач веде облік переглянутого: які фільми й серіали дивиться, на якій серії зупинився, що планує. Він ставить оцінки, бачить свою статистику, а на головній показуються тренди.

**Стек:** Python 3.13 · FastAPI · SQLAlchemy 2 (async) + asyncpg · PostgreSQL 16 · Redis 7 · Nginx · Alembic · Docker Compose

---

## Зміст
1. [Швидкий старт](#1-швидкий-старт)
2. [Доменний аналіз](#2-доменний-аналіз)
3. [Специфікація API](#3-специфікація-api)
4. [Піковий сценарій навантаження](#4-піковий-сценарій-навантаження-high-load-scenario)
5. [Архітектура](#5-архітектура)
6. [Аналіз вузьких місць](#6-аналіз-вузьких-місць-bottleneck-analysis)
7. [ЛР2: Stateless-архітектура](#7-лр2-stateless-архітектура)
8. [Структура репозиторію](#8-структура-репозиторію)
9. [Розподіл відповідальності (RACI)](#9-розподіл-відповідальності-raci)

---

## 1. Швидкий старт

Потрібен лише **Docker Desktop** (Mac або Windows) з Docker Compose v2. Усі команди нижче однакові для Terminal на Mac і PowerShell на Windows.

```bash
git clone https://github.com/NazarFrazovir/Watchtrack.git
cd Watchtrack
docker compose up --build -d
```

Одна команда піднімає все середовище:
1. **PostgreSQL** і **Redis**, після чого чекає, поки обидва стануть healthy;
2. одноразову задачу **migrate**: міграції (`alembic upgrade head`) і демо-дані, після чого задача завершується;
3. **два інстанси API** (`api-1`, `api-2`) з одного образу;
4. балансувальник **Nginx** перед ними.

```bash
docker compose ps        # migrate: Exited (0); api-1, api-2, db, redis: healthy; lb: running
```

| Що | Адреса |
|---|---|
| **Головна точка входу** (балансувальник, round-robin) | http://localhost:8000 |
| Swagger UI | http://localhost:8000/docs |
| Інстанс api-1 напряму | http://localhost:8001 |
| Інстанс api-2 напряму | http://localhost:8002 |
| PostgreSQL | `localhost:5433`, user/pass/db: `watchtrack` |
| Redis | `localhost:6380`, пароль: `watchtrack` |

**Демо-користувачі:** `alex`, `maria`, `ivan`, пароль `watchtrack`.

Порти й паролі змінюються через `.env` (зразок у `.env.example`).

### Оновлення з ЛР1 (якщо стек ЛР1 вже запущений)

У ЛР1 був один контейнер `api` і мережа без фіксованої підмережі. Перед першим запуском ЛР2 зупини старий стек. Прапорець `-v` **не** додавай, тоді дані залишаться:

```bash
docker compose down --remove-orphans
docker compose up --build -d
```

Задача migrate сама застосує нову міграцію `0002` і встановить демо-користувачам з ЛР1 пароль `watchtrack`.

### Перевірка збереження даних (persistence)

```bash
docker compose restart db redis       # перезапуск сховищ
docker compose down && docker compose up -d   # або повне пересоздання контейнерів
```

Дані лежать у named volumes `pgdata` (PostgreSQL) і `redisdata` (Redis, режим AOF), тому користувачі, списки й активні сесії зберігаються. Повне очищення виконується лише явно: `docker compose down -v`.

### Якщо щось не працює

| Симптом | Що робити |
|---|---|
| `port is already allocated` (8000–8002, 5433, 6380) | Змінити порт у `.env` (`API_PORT`, `API1_PORT`, `API2_PORT`, `DB_PORT`, `REDIS_PORT`) |
| `Pool overlaps with other one on this host` | Підмережа `172.28.5.0/24` зайнята іншою мережею (VPN, інший проєкт). Заміни її в `docker-compose.yml` (`subnet`, `ipv4_address`) і в `docker/nginx/nginx.conf`, потім `docker compose up --build -d` |
| Контейнер `migrate` у стані `Exited (1)` | `docker compose logs migrate`. Найчастіше причина — старий стек ЛР1: виконай `docker compose down --remove-orphans` |
| Незрозумілі символи `[32m` у виводі скриптів (стара консоль Windows) | Запусти з вимкненими кольорами: `docker compose run --rm -e NO_COLOR=1 tester` |
| Після зміни `docker/nginx/nginx.conf` нічого не змінилося | Конфіг вбудований в образ: `docker compose up --build -d lb` |

### Корисні команди

```bash
docker compose logs -f lb                       # балансувальник: видно, який інстанс обробив запит
docker compose logs -f api-1 api-2              # логи інстансів
docker compose exec db psql -U watchtrack       # консоль БД
docker compose exec redis redis-cli -a watchtrack --no-auth-warning   # консоль Redis
docker compose down -v && docker compose up --build -d                # чистий старт з нуля
```

### Запуск без Docker (для розробки)

```bash
python -m venv .venv
source .venv/bin/activate                       # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
docker compose up -d db redis                   # лише сховища
# Mac/Linux:
export DATABASE_URL=postgresql+asyncpg://watchtrack:watchtrack@localhost:5433/watchtrack
export REDIS_URL=redis://:watchtrack@localhost:6380/0
# Windows PowerShell:
#   $env:DATABASE_URL="postgresql+asyncpg://watchtrack:watchtrack@localhost:5433/watchtrack"
#   $env:REDIS_URL="redis://:watchtrack@localhost:6380/0"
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

Повна інтерактивна специфікація: **Swagger UI** за адресою http://localhost:8000/docs. Щоб викликати захищені ендпоінти зі Swagger, натисни **Authorize** і встав токен з `POST /auth/login`. Усі бізнес-ендпоінти мають префікс `/api/v1`. Кожна відповідь містить заголовки `X-Instance-ID` (який інстанс обробив запит) і `X-Worker-PID`.

### Каталог

| Метод | Шлях | Опис | Коди |
|---|---|---|---|
| `POST` | `/titles` | Додати фільм/серіал разом із сезонами та серіями | 201, 422 |
| `GET` | `/titles` | Каталог: фільтри `type`, `genre`, `year`, пошук `q`, сортування `sort`, пагінація `limit`/`offset` | 200, 422 |
| `GET` | `/titles/{id}` | Сторінка тайтлу: сезони, середня оцінка, кількість глядачів | 200, 404 |
| `PATCH` | `/titles/{id}` | Часткове оновлення | 200, 404, 422 |
| `DELETE` | `/titles/{id}` | Видалення (каскадно) | 204, 404 |
| `POST` | `/titles/{id}/seasons` | Додати сезон | 201, 404, 409, 422 |
| `GET` | `/titles/{id}/seasons/{n}` | Сезон зі списком серій | 200, 404 |
| `POST` | `/titles/{id}/seasons/{n}/episodes` | Вийшла нова серія | 201, 404, 409 |
| `GET` | `/trending` | Популярне за N днів (`days`, `limit`, `type`). Спільний кеш у Redis, заголовок `X-Cache: HIT/MISS/BYPASS` | 200 |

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

Службовий `GET /health` повертає інстанс, PID і стан з'єднань із БД та Redis (`200`, або `503`, якщо БД недоступна).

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

Розгортається цей сервіс як **кілька взаємозамінних інстансів** за балансувальником (ЛР2). Увесь стан, що переживає запит, живе у двох централізованих сховищах:

| Сховище | Що зберігає | Консистентність |
|---|---|---|
| **PostgreSQL** | бізнес-дані: користувачі, каталог, списки, відмітки | строга (ACID-транзакції) |
| **Redis** | сесії, кеш трендів, лічильники невдалих входів | сесії й лічильники — атомарні команди; кеш — eventual (TTL 60 с) |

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

### Діаграма контейнерів (C4, рівень Container)

Суцільні лінії — реалізовано (ЛР1–ЛР2). Пунктир — заплановано в наступних роботах. Усі схеми також збережені як PNG у папці `docs/` (для звіту).

```mermaid
flowchart TB
    user(["👤 Користувач<br/>[Person]"])

    subgraph system ["WatchTrack [Software System]"]
        lb["<b>Load Balancer</b><br/>[Container: Nginx]<br/>round-robin, без sticky sessions,<br/>failover на живий інстанс"]
        api1["<b>API instance api-1</b><br/>[Container: Python, FastAPI]<br/>stateless"]
        api2["<b>API instance api-2</b><br/>[Container: Python, FastAPI]<br/>stateless"]
        db[("<b>Database</b><br/>[Container: PostgreSQL 16]<br/>бізнес-дані")]
        redis[("<b>State Store</b><br/>[Container: Redis 7, AOF]<br/>сесії, кеш, лічильники")]
        migr["<b>migrate</b> [одноразова задача]<br/>Alembic + демо-дані,<br/>виконується один раз до старту API"]

        mq[["Message Broker<br/>[RabbitMQ]"]]:::planned
        worker["Workers<br/>агрегати, сповіщення"]:::planned
    end

    tmdb["TMDB API<br/>[External System]"]:::planned

    user -- "HTTP :8000" --> lb
    lb -- "HTTP" --> api1
    lb -- "HTTP" --> api2
    api1 -- "SQL/TCP 5432" --> db
    api2 -- "SQL/TCP 5432" --> db
    api1 -- "RESP/TCP 6379" --> redis
    api2 -- "RESP/TCP 6379" --> redis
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
    client(["HTTP-клієнт / Nginx"])

    subgraph api ["API instance (FastAPI) — однаковий для api-1, api-2, …"]
        mw["Middleware<br/>X-Instance-ID, X-Worker-PID, X-Process-Time-Ms"]

        subgraph routers ["Routers — HTTP-шар"]
            direction LR
            r_auth["auth<br/>login / logout / me"] ~~~ r_me["me<br/>трекінг через сесію"] ~~~ r_titles["titles<br/>каталог, тренди"] ~~~ r_users["users / tracking<br/>(ЛР1)"] ~~~ r_health["health"]
        end

        dep["Auth dependency<br/>Bearer → сесія з Redis<br/>на КОЖЕН запит"]

        subgraph services ["Services — бізнес-логіка"]
            direction LR
            s_auth["auth<br/>вхід, ліміт спроб"] ~~~ s_sessions["sessions<br/>сховище сесій"] ~~~ s_tracking["tracking<br/>статуси, advisory-lock"] ~~~ s_titles["titles"] ~~~ s_stats["stats<br/>тренди + кеш"]
        end

        orm["SQLAlchemy ORM<br/>+ пул з'єднань"]
        rc["redis.asyncio<br/>+ пул з'єднань"]
    end

    db[("PostgreSQL")]
    redis[("Redis")]

    client --> mw --> routers
    routers --> dep
    routers --> services
    services --> orm -- "asyncpg" --> db
    services --> rc --> redis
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
| BN-1 | Тренди | CPU, I/O | ✅ ЛР2: спільний кеш у Redis з TTL 60 с. Далі: лічильники в Redis (sorted set по днях) |
| BN-2 | Відмітка серії | Connection pool, WAL I/O | Черга подій (RabbitMQ), батч-вставки, PgBouncer, менше round-trip |
| BN-3 | Сторінка тайтлу | Read amplification | Cache-aside у Redis, денормалізовані лічильники |
| BN-4 | Пошук | Seq Scan | `pg_trgm` + GIN або OpenSearch, keyset-пагінація |
| BN-5 | Статистика | Обчислення на льоту | Інкрементальні агрегати, оновлювані воркером |

Спільна архітектурна точка відмови: **один інстанс PostgreSQL** (SPOF, немає реплік для читання). Розв'язується реплікацією в наступних роботах. Єдиний інстанс API як точку відмови усунено в ЛР2: тепер їх два за балансувальником.

---

## 7. ЛР2: Stateless-архітектура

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
| | **Кеш трендів** | Redis `cache:trending:v1:<days>:<limit>:<type>`, TTL 60 с | Одна версія кешу на всю систему |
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
| `docker-compose.yml`, `docker/nginx/` | Redis, migrate, api-1, api-2, Nginx |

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
    participant LB as Nginx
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
| `lb` | `wt-lb` | Nginx, round-robin, failover | **8000** |
| `api-1` | `wt-api-1` | інстанс API (`INSTANCE_ID=api-1`) | 8001 |
| `api-2` | `wt-api-2` | інстанс API (`INSTANCE_ID=api-2`), **той самий образ** | 8002 |
| `migrate` | `watchtrack-migrate-1` | одноразово: міграції + демо-дані | — |
| `db` | `wt-db` | PostgreSQL | 5433 |
| `redis` | `wt-redis` | Redis (AOF, пароль) | 6380 |

**Як ідентифікується вузол:**
- заголовок відповіді **`X-Instance-ID`** (`api-1` / `api-2`; без змінної середовища — hostname контейнера) і **`X-Worker-PID`**;
- `GET /health` → `{"instance": "api-1", "pid": 7, …}`;
- `served_by` у `/auth/me`, `issued_by` у `/auth/login`;
- префікс `[api-1]` у кожному рядку логу; у лозі Nginx видно `instance=api-2 upstream=172.28.5.12:8000`.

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

**Як додати третій інстанс:** скопіюй блок `api-2` у `docker-compose.yml` як `api-3` (IP `172.28.5.13`, порт 8003), додай рядок `server 172.28.5.13:8000 …` у `docker/nginx/nginx.conf` і виконай `docker compose up --build -d`. Код змінювати не треба.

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

**Postman:** імпортуй `docs/postman/WatchTrack-LR2.postman_collection.json` → **Run collection**. 16 запитів, 34 перевірки, кожна звіряє `X-Instance-ID`.

**Вручну (ланцюжок POST → api-1, GET → api-2, PUT → api-2, GET → api-1):**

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
3. **Failover балансувальника.** `proxy_next_upstream error` відправляє запит на api-2, якщо api-1 не приймає з'єднання. Неідемпотентні методи (POST) Nginx повторює лише тоді, коли запит ще не дійшов до вузла, тому дублів не буде.
4. **Ідемпотентність.** Якщо відповідь загубилася після `COMMIT`, клієнт повторює запит (у скрипті є retry з експоненційною паузою). Повторна відмітка дає `200`, а не дубль: складений PK + `ON CONFLICT DO NOTHING`.

Повернення вузла:

```bash
docker start wt-api-1        # той самий статичний IP → Nginx повертає його в ротацію (≤10 с)
docker compose ps
```

#### В. Додаткові сценарії

| Сценарій | Команда | Результат |
|---|---|---|
| Перезапуск Redis | `docker compose restart redis` | Сесії живі (AOF + volume `redisdata`) |
| Redis недоступний | `docker compose stop redis` | Каталог працює; тренди віддаються з БД (`X-Cache: BYPASS`); вхід → `503 state_store_unavailable`, а не «тихі» сесії в пам'яті. `/health` → `degraded` |
| Перезапуск БД | `docker compose restart db` | `pool_pre_ping` перепідключає інстанси, дані на місці |
| Обидва API впали | `docker kill wt-api-1 wt-api-2` | `502` від Nginx. Після `docker start` — робота триває з того самого стану |

### 7.6. Оновлена архітектура (C4 Component): кілька stateless-інстансів

```mermaid
flowchart TB
    client(["Клієнт<br/>(браузер, Postman, tester)"])
    lb["<b>Nginx</b> [Load Balancer]<br/>round-robin · без sticky sessions<br/>failover: proxy_next_upstream"]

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
| Сесії в пам'яті / sticky sessions | «Розлогінює» після переходу на інший вузол чи його падіння | Сесії в Redis, Nginx без `ip_hash`/sticky |
| Локальний кеш | Різні відповіді від різних вузлів, «стрибки» даних | Кеш лише в Redis |
| Локальні лічильники й ліміти | Ліміт множиться на кількість вузлів | `INCR` у Redis |
| Локальні блокування | Гонки між вузлами | Advisory-lock у PostgreSQL |
| Файли на локальному диску (завантаження) | Файл є лише на одному вузлі | Не використовуємо (в аудиті є перевірка `open(…, 'w')`) |
| Побічні ефекти старту (міграції, cron у кожному вузлі) | Подвійне виконання | Окрема задача `migrate` + блокування |
| Тести лише через один вузол | Проблема не помітна до продакшну | Тести навмисно чергують вузли й вбивають їх |

**Чому непрозорий токен у Redis, а не JWT?** JWT теж не потребує стану на сервері, але його не можна відкликати до завершення терміну дії. Сесія в Redis дає миттєвий logout на всіх вузлах (крок 14–15 перевірки) і ковзний TTL, а коштує один швидкий запит до Redis. У Redis зберігається SHA-256 токена, а не сам токен.

**Консистентність.** Бізнес-дані (списки, відмітки) мають строгу консистентність: одна PostgreSQL, транзакції, блокування, тож будь-який вузол одразу бачить свіжий запис. Тренди мають **eventual consistency** (TTL 60 с): усі вузли бачать однакову, можливо трохи застарілу, версію. Для трендів це прийнятно, для списків користувача — ні.

---

## 8. Структура репозиторію

```
Watchtrack/
├── app/
│   ├── main.py              # FastAPI-застосунок, middleware (X-Instance-ID), підключення роутерів
│   ├── config.py            # незмінні налаштування зі змінних середовища (INSTANCE_ID, REDIS_URL, TTL…)
│   ├── database.py          # async engine, пул з'єднань PostgreSQL
│   ├── redis_client.py      # клієнт Redis (ЛР2)
│   ├── security.py          # scrypt-хеш паролів, токени сесій (ЛР2)
│   ├── models.py            # ORM-моделі (6 сутностей)
│   ├── schemas.py           # Pydantic-схеми: валідація і відповіді
│   ├── errors.py            # доменні винятки, єдиний формат помилок (401/429/503 — ЛР2)
│   ├── routers/
│   │   ├── common.py        #   спільні залежності, зокрема Auth (сесія з Redis)
│   │   ├── auth.py          #   /auth/login, /auth/logout, /auth/me (ЛР2)
│   │   ├── me.py            #   /me/* — трекінг через сесію (ЛР2)
│   │   ├── health.py
│   │   ├── users.py
│   │   ├── titles.py        #   каталог і тренди
│   │   └── tracking.py      #   /users/{id}/* (ЛР1)
│   └── services/
│       ├── auth.py          #   вхід і ліміт невдалих спроб (ЛР2)
│       ├── sessions.py      #   сховище сесій у Redis (ЛР2)
│       ├── users.py
│       ├── titles.py
│       ├── tracking.py
│       └── stats.py         #   статистика, тренди + кеш у Redis
├── alembic/versions/        # 0001 — схема, 0002 — password_hash (ЛР2)
├── scripts/
│   ├── seed.py              # демо-дані
│   ├── state_audit.py       # аудит стану в коді (ЛР2)
│   ├── consistency_check.py # cross-instance consistency (ЛР2)
│   ├── resilience_test.py   # падіння інстансу (ЛР2)
│   └── httpclient.py        # HTTP-клієнт для скриптів (stdlib)
├── docker/
│   ├── entrypoint.sh        # режими migrate / api
│   └── nginx/               # балансувальник: Dockerfile + nginx.conf
├── docs/
│   ├── *.png                # архітектурні схеми для звіту
│   └── postman/             # Postman-колекція ЛР2
├── Dockerfile
├── docker-compose.yml       # db, redis, migrate, api-1, api-2, lb, tester
├── .env.example
├── requirements.txt / requirements-dev.txt
└── pyproject.toml           # конфігурація ruff (стиль коду)
```

---

## 9. Розподіл відповідальності (RACI)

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
| **ЛР2:** мульти-інстансне розгортання | `docker-compose.yml`, `docker/nginx/`, `docker/entrypoint.sh` | R, A |
| **ЛР2:** тести консистентності й відмовостійкості | `scripts/consistency_check.py`, `scripts/resilience_test.py`, `docs/postman/` | R, A |

// ЛР5: спільна частина навантажувальних сценаріїв WatchTrack (k6).
//
// Профіль навантаження (детермінований, однаковий для всіх сценаріїв):
//   warm-up (WARMUP, WARMUP_VUS) → ступені LEVELS по STAGE_DURATION кожен, з паузою GAP між ними.
//   Кожен ступінь — окремий k6-сценарій `load_<рівень>`, тож метрики рахуються ПО СТУПЕНЯХ
//   (k6 сам по собі дає лише підсумок за весь тест).
//   Паралельно з кожним ступенем сценарій `mon_<рівень>` раз на секунду знімає стан PostgreSQL
//   і пулу з'єднань (/api/v1/lab/db-stats) — щоб довести, де саме вузьке місце.
//
// Моделі навантаження (MODEL):
//   closed (за замовчуванням) — фіксована кількість віртуальних користувачів (VUs): 10 → 25 → 50 → 100 → 200;
//   open — фіксована інтенсивність прибуття запитів (RPS) незалежно від того, як швидко відповідає
//          система: показує реальну затримку без Coordinated Omission (див. README, розділ 10).
//
// Параметри (k6 run -e KEY=value):
//   LEVELS=10,25,50,100,200   STAGE_DURATION=30s   WARMUP=20s   WARMUP_VUS=5   GAP=3
//   THINK=0.1 (с між ітераціями, ±50%)   CACHE=on|off   LABEL=baseline   MODEL=closed|open
//   USERS=200 (тестові користувачі для B і C)   FLUSH=1 (очистити кеш перед тестом)

import { check, sleep } from 'k6';
import exec from 'k6/execution';
import http from 'k6/http';
import { Rate, Trend } from 'k6/metrics';

// --------------------------------------- Конфігурація ---------------------------------------

export const BASE = (__ENV.BASE_URL || 'http://localhost:8000').replace(/\/$/, '');
export const API = `${BASE}/api/v1`;
export const MODEL = __ENV.MODEL === 'open' ? 'open' : 'closed';
export const LEVELS = (__ENV.LEVELS || (MODEL === 'open' ? '50,100,200,400,800' : '10,25,50,100,200'))
  .split(',')
  .map((v) => parseInt(v.trim(), 10))
  .filter((v) => v > 0);
export const STAGE_S = parseDuration(__ENV.STAGE_DURATION || '30s');
export const WARMUP_S = parseDuration(__ENV.WARMUP || '20s');
export const WARMUP_VUS = parseInt(__ENV.WARMUP_VUS || '5', 10);
export const GAP_S = parseInt(__ENV.GAP || '3', 10);
export const THINK = parseFloat(__ENV.THINK || '0.1');
export const CACHE_OFF = (__ENV.CACHE || 'on') === 'off';
export const LABEL = __ENV.LABEL || (CACHE_OFF ? 'cache-off' : 'baseline');
export const USERS = parseInt(__ENV.USERS || '200', 10);
export const PASSWORD = 'loadtest-123';
const MAX_VUS = parseInt(__ENV.MAX_VUS || '400', 10);

export function parseDuration(value) {
  const m = String(value).trim().match(/^(\d+(?:\.\d+)?)(ms|s|m)?$/);
  if (!m) throw new Error(`Невірна тривалість: ${value}`);
  const n = parseFloat(m[1]);
  return m[2] === 'm' ? n * 60 : m[2] === 'ms' ? n / 1000 : n;
}

export function stageId(level) {
  return (MODEL === 'open' ? 'rps' : 'vu') + String(level).padStart(4, '0');
}

// -------------------------------------- Власні метрики --------------------------------------

export const cacheHit = new Rate('cache_hit'); // частка X-Cache: HIT серед кешованих відповідей
const dbXactRate = new Trend('db_xact_rate'); // транзакцій PostgreSQL за секунду
const dbTupleRate = new Trend('db_tuple_rate'); // рядків, прочитаних PostgreSQL за секунду
const dbConnections = new Trend('db_connections'); // відкритих з'єднань з БД (усі інстанси)
const dbActive = new Trend('db_active'); // запитів, що саме виконуються в БД
const dbLockWaits = new Trend('db_lock_waits'); // запитів, що чекають на блокування
const poolCheckedOut = new Trend('pool_checked_out'); // зайнятих з'єднань пулу інстансу
// ЛР6: репліка (порожньо в топології Single Primary)
const replicaXactRate = new Trend('replica_xact_rate'); // транзакцій на репліці за секунду
const replicaTupleRate = new Trend('replica_tuple_rate'); // рядків, прочитаних на репліці за секунду
const replicationLagMs = new Trend('replication_lag_ms'); // replay_lag з pg_stat_replication

// --------------------------------------- Опції тесту ----------------------------------------

/** options для k6: warm-up + по сценарію навантаження й моніторингу на кожен ступінь. */
export function buildOptions({ cacheable = true } = {}) {
  const scenarios = {};
  const thresholds = {};
  let t = 0;
  if (WARMUP_S > 0) {
    // Розігрів: пули з'єднань, DNS, кеш Redis, page cache PostgreSQL. У результати не входить.
    scenarios.warmup = {
      executor: 'constant-vus',
      vus: WARMUP_VUS,
      duration: `${WARMUP_S}s`,
      startTime: '0s',
      gracefulStop: '2s',
    };
    t += WARMUP_S + GAP_S;
  }
  for (const level of LEVELS) {
    const id = stageId(level);
    const load =
      MODEL === 'open'
        ? {
            executor: 'constant-arrival-rate',
            rate: level,
            timeUnit: '1s',
            preAllocatedVUs: Math.min(level, 100),
            maxVUs: MAX_VUS,
          }
        : { executor: 'constant-vus', vus: level };
    scenarios[`load_${id}`] = { ...load, duration: `${STAGE_S}s`, startTime: `${t}s`, gracefulStop: '2s' };
    scenarios[`mon_${id}`] = {
      executor: 'constant-vus',
      vus: 1,
      duration: `${STAGE_S}s`,
      startTime: `${t}s`,
      gracefulStop: '2s',
      exec: 'monitor',
    };
    t += STAGE_S + GAP_S;

    // Пороги-«заглушки» (завжди виконуються) потрібні, щоб k6 порахував метрики окремо для
    // кожного ступеня (submetrics) і віддав їх у handleSummary. Справжній SLO оцінює звіт.
    const ld = `scenario:load_${id}`;
    const mn = `scenario:mon_${id}`;
    thresholds[`http_req_duration{${ld}}`] = ['p(99)>=0'];
    thresholds[`http_reqs{${ld}}`] = ['count>=0'];
    thresholds[`http_req_failed{${ld}}`] = ['rate>=0'];
    thresholds[`iterations{${ld}}`] = ['count>=0'];
    if (cacheable) thresholds[`cache_hit{${ld}}`] = ['rate>=0'];
    if (MODEL === 'open') thresholds[`dropped_iterations{${ld}}`] = ['count>=0'];
    for (const m of [
      'db_xact_rate', 'db_tuple_rate', 'db_connections', 'db_active', 'db_lock_waits', 'pool_checked_out',
      'replica_xact_rate', 'replica_tuple_rate', 'replication_lag_ms',
    ]) {
      thresholds[`${m}{${mn}}`] = ['avg>=0'];
    }
  }
  return {
    scenarios,
    thresholds,
    summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)', 'count'],
    setupTimeout: '300s',
    teardownTimeout: '300s',
    userAgent: 'watchtrack-k6-lab5',
  };
}

/** Додає пороги для метрик окремих кроків (тег name), щоб у звіті була затримка кожного ендпоінта. */
export function withEndpoints(options, names) {
  for (const name of names) options.thresholds[`http_req_duration{name:${name}}`] = ['p(99)>=0'];
  return options;
}

// ------------------------------------------ HTTP ------------------------------------------

/** Параметри запиту: тег name (групує URL з різними id), Bearer-токен, обхід кешу при CACHE=off. */
export function p(name, { token, json = false, expected } = {}) {
  const headers = { Accept: 'application/json' };
  if (json) headers['Content-Type'] = 'application/json';
  if (token) headers.Authorization = `Bearer ${token}`;
  if (CACHE_OFF) headers['X-Cache-Bypass'] = '1';
  const params = { headers, tags: { name } };
  if (expected) params.responseCallback = http.expectedStatuses(...expected);
  return params;
}

export function get(url, name, opts = {}) {
  const res = http.get(url, p(name, opts));
  const cached = res.headers['X-Cache'];
  if (cached) cacheHit.add(cached === 'HIT');
  return res;
}

export function send(method, url, body, name, opts = {}) {
  const payload = body === undefined ? null : JSON.stringify(body);
  return http.request(method, url, payload, p(name, { ...opts, json: body !== undefined }));
}

export function ok(res, name, statuses = [200]) {
  return check(res, { [`${name} → ${statuses.join('/')}`]: (r) => statuses.includes(r.status) });
}

export function think() {
  if (THINK > 0) sleep(THINK * (0.5 + Math.random()));
}

/** Вибір із «популярністю» за законом Ципфа: перший елемент найпопулярніший (як серіал прем'єри). */
export function zipf(items) {
  let total = 0;
  for (let i = 0; i < items.length; i++) total += 1 / (i + 1);
  let r = Math.random() * total;
  for (let i = 0; i < items.length; i++) {
    r -= 1 / (i + 1);
    if (r <= 0) return items[i];
  }
  return items[items.length - 1];
}

export function pick(items) {
  return items[Math.floor(Math.random() * items.length)];
}

// --------------------------------------- Підготовка ---------------------------------------

/** Каталог з демо-даних: id тайтлів (за зростанням — тайтл 1 найпопулярніший), сезони, серії. */
export function discoverCatalog() {
  const res = http.get(`${API}/titles?limit=100&sort=name`, p('setup'));
  if (res.status !== 200) throw new Error(`Каталог недоступний (${res.status}). Чи запущено docker compose up?`);
  const items = res.json('items').filter((t) => !t.name.startsWith('lt5-'));
  items.sort((a, b) => a.id - b.id);
  const series = [];
  for (const t of items.filter((x) => x.type === 'series')) {
    const details = http.get(`${API}/titles/${t.id}`, p('setup')).json();
    const seasons = details.seasons.filter((s) => s.episodes_count > 0).map((s) => s.number);
    const episodes = [];
    for (const n of seasons) {
      const season = http.get(`${API}/titles/${t.id}/seasons/${n}`, p('setup')).json();
      for (const e of season.episodes) episodes.push(e.id);
    }
    series.push({ id: t.id, seasons, episodes });
  }
  return {
    titles: items.map((t) => t.id),
    series,
    movies: items.filter((t) => t.type === 'movie').map((t) => t.id),
  };
}

/** Тестові користувачі lt5_u001…: вхід, а якщо їх ще немає — реєстрація. Повертає токени сесій. */
export function ensureUsers(count) {
  const tokens = [];
  const names = [];
  for (let i = 1; i <= count; i++) names.push(`lt5_u${String(i).padStart(3, '0')}`);
  const login = (batch) =>
    http.batch(
      batch.map((u) => ({
        method: 'POST',
        url: `${API}/auth/login`,
        body: JSON.stringify({ username: u, password: PASSWORD }),
        params: p('setup', { json: true, expected: [200, 401] }),
      })),
    );
  // Пачками по 20: вхід — це scrypt (CPU), паралельно на всіх інстансах.
  for (let i = 0; i < names.length; i += 20) {
    const batch = names.slice(i, i + 20);
    const missing = [];
    login(batch).forEach((r, k) => (r.status === 200 ? tokens.push(r.json('access_token')) : missing.push(batch[k])));
    if (missing.length) {
      http.batch(
        missing.map((u) => ({
          method: 'POST',
          url: `${API}/users`,
          body: JSON.stringify({ username: u, email: `${u}@loadtest.example`, password: PASSWORD }),
          params: p('setup', { json: true, expected: [201, 409] }),
        })),
      );
      login(missing).forEach((r) => {
        if (r.status !== 200) throw new Error(`Не вдалося увійти тестовим користувачем (${r.status}): ${r.body}`);
        tokens.push(r.json('access_token'));
      });
    }
  }
  return tokens;
}

/** Специфікація середовища для звіту: ресурси, пул, БД, кеш, кількість вузлів у балансувальнику. */
export function describeEnvironment() {
  const env = { base_url: BASE, limits: __ENV.LIMITS || null };
  const health = http.get(`${BASE}/health`, p('setup'));
  env.lb_backend = health.headers['X-Lb-Backend'] || health.headers['X-LB-Backend'] || null;
  const lab = http.get(`${API}/lab/env`, p('setup'));
  if (lab.status === 200) Object.assign(env, lab.json());
  else env.warning = `/lab/env → ${lab.status}: увімкни ENABLE_LAB_ENDPOINTS=true`;
  env.instances_up = countUpServers(env.lb_backend);
  if (__ENV.FLUSH === '1') {
    const r = http.del(`${API}/lab/cache`, null, p('setup'));
    env.cache_flushed = r.status === 200;
  }
  return env;
}

function countUpServers(backend) {
  if (!__ENV.LB_STATS_URL || !backend) return null;
  const res = http.get(__ENV.LB_STATS_URL, p('setup'));
  if (res.status !== 200) return null;
  const lines = res.body.split('\n');
  const header = lines[0].replace(/^# /, '').split(',');
  const col = (name) => header.indexOf(name);
  let up = 0;
  for (const line of lines.slice(1)) {
    const f = line.split(',');
    if (f[col('pxname')] === backend && !['FRONTEND', 'BACKEND'].includes(f[col('svname')]) && f[col('status')] === 'UP') up++;
  }
  return up;
}

// --------------------------------- Моніторинг БД під час тесту ---------------------------------

let previous = null; // попередній знімок — у межах одного VU моніторингу

export function monitor() {
  const res = http.get(`${API}/lab/db-stats`, { headers: { Accept: 'application/json' }, tags: { name: 'monitor' } });
  if (res.status === 200) {
    const s = res.json();
    if (previous && s.ts > previous.ts) {
      const dt = s.ts - previous.ts;
      dbXactRate.add(Math.max(0, (s.xacts - previous.xacts) / dt));
      dbTupleRate.add(Math.max(0, (s.tuples - previous.tuples) / dt));
      if (s.replica_xacts !== undefined && previous.replica_xacts !== undefined) {
        replicaXactRate.add(Math.max(0, (s.replica_xacts - previous.replica_xacts) / dt));
        replicaTupleRate.add(Math.max(0, (s.replica_tuples - previous.replica_tuples) / dt));
      }
    }
    if (s.replica_status === 'ok') replicationLagMs.add(s.replication_lag_ms || 0);
    previous = s;
    dbConnections.add(s.connections);
    dbActive.add(s.active);
    dbLockWaits.add(s.lock_waits);
    poolCheckedOut.add(s.pool_checked_out);
  }
  sleep(1);
}

// ------------------------------------------ Звіт ------------------------------------------

const round = (v, d = 1) => (v === undefined || v === null || Number.isNaN(v) ? null : Math.round(v * 10 ** d) / 10 ** d);

function values(data, name) {
  return (data.metrics[name] && data.metrics[name].values) || {};
}

/** handleSummary: JSON для звіту (load-tests/results/<сценарій>-<мітка>.json) + таблиця в консолі. */
export function summarize(data, scenario, title, endpointNames = []) {
  const stages = LEVELS.map((level) => {
    const id = stageId(level);
    const ld = `{scenario:load_${id}}`;
    const mn = `{scenario:mon_${id}}`;
    const dur = values(data, `http_req_duration${ld}`);
    const reqs = values(data, `http_reqs${ld}`);
    const fail = values(data, `http_req_failed${ld}`);
    const iters = values(data, `iterations${ld}`);
    const hits = values(data, `cache_hit${ld}`);
    return {
      level,
      requests: reqs.count || 0,
      rps: round((reqs.count || 0) / STAGE_S),
      iterations_per_s: round((iters.count || 0) / STAGE_S, 2),
      avg: round(dur.avg, 2),
      p50: round(dur.med, 2),
      p90: round(dur['p(90)'], 2),
      p95: round(dur['p(95)'], 2),
      p99: round(dur['p(99)'], 2),
      max: round(dur.max, 2),
      error_rate: round((fail.rate || 0) * 100, 3),
      cache_hit_ratio: hits.rate === undefined ? null : round(hits.rate * 100, 1),
      dropped_iterations: MODEL === 'open' ? values(data, `dropped_iterations${ld}`).count || 0 : null,
      db: {
        xact_rate: round(values(data, `db_xact_rate${mn}`).avg),
        tuple_rate: round(values(data, `db_tuple_rate${mn}`).avg, 0),
        connections_max: values(data, `db_connections${mn}`).max ?? null,
        active_avg: round(values(data, `db_active${mn}`).avg, 2),
        active_max: values(data, `db_active${mn}`).max ?? null,
        lock_waits_max: values(data, `db_lock_waits${mn}`).max ?? null,
        pool_checked_out_max: values(data, `pool_checked_out${mn}`).max ?? null,
        // ЛР6
        replica_xact_rate: round(values(data, `replica_xact_rate${mn}`).avg),
        replica_tuple_rate: round(values(data, `replica_tuple_rate${mn}`).avg, 0),
        replication_lag_ms_max: round(values(data, `replication_lag_ms${mn}`).max, 1),
      },
    };
  });
  const endpoints = endpointNames.map((name) => {
    const d = values(data, `http_req_duration{name:${name}}`);
    return { name, count: d.count || 0, avg: round(d.avg, 2), p50: round(d.med, 2), p95: round(d['p(95)'], 2), p99: round(d['p(99)'], 2) };
  });
  const result = {
    scenario,
    title,
    label: LABEL,
    model: MODEL,
    cache: CACHE_OFF ? 'off' : 'on',
    stage_seconds: STAGE_S,
    warmup_seconds: WARMUP_S,
    think_seconds: THINK,
    finished_at: new Date().toISOString(),
    duration_s: round(data.state.testRunDurationMs / 1000),
    env: (data.setup_data && data.setup_data.env) || null,
    stages,
    endpoints,
    checks_failed: values(data, 'checks').fails || 0,
  };
  const file = `results/${scenario}-${LABEL}.json`;
  return { stdout: consoleTable(result, file), [file]: JSON.stringify(result, null, 2) };
}

function consoleTable(r, file) {
  const unit = r.model === 'open' ? 'RPS ціль' : 'VUs';
  const lines = [
    '',
    `=== ${r.title} · ${r.label} · модель ${r.model}, кеш ${r.cache}, ${r.stage_seconds} с на ступінь ===`,
    `інстансів у пулі: ${r.env && r.env.instances_up !== null ? r.env.instances_up : '?'}  ·  ліміти: ${(r.env && r.env.limits) || '—'}`,
    '',
    `${unit.padStart(8)} ${'RPS'.padStart(8)} ${'avg'.padStart(8)} ${'p50'.padStart(8)} ${'p95'.padStart(8)} ${'p99'.padStart(8)} ${'помилки'.padStart(8)} ${'HIT%'.padStart(6)} ${'БД tx/s'.padStart(8)} ${'пул max'.padStart(7)}`,
  ];
  for (const s of r.stages) {
    const f = (v, w = 8) => String(v === null || v === undefined ? '—' : v).padStart(w);
    lines.push(
      `${f(s.level)} ${f(s.rps)} ${f(s.avg)} ${f(s.p50)} ${f(s.p95)} ${f(s.p99)} ${f(`${s.error_rate}%`)} ${f(s.cache_hit_ratio, 6)} ${f(s.db.xact_rate)} ${f(s.db.pool_checked_out_max, 7)}`,
    );
  }
  lines.push('', 'Затримки в мс. Результат збережено: load-tests/' + file, 'Звіт і графіки: docker compose run --rm report', '');
  return lines.join('\n');
}

// ЛР5 · Scenario A — Read-Intensive: «ніч прем'єри», тисячі людей оновлюють сторінки каталогу.
// Ресурсний профіль: шар кешу (Redis), CPU реплік API (серіалізація JSON), читання з PostgreSQL при MISS.
//
//   docker compose run --rm k6 run scenario-a-read.js                       # baseline (кеш увімкнено, теплий)
//   docker compose run --rm k6 run -e CACHE=off scenario-a-read.js          # кеш вимкнено (усе з БД)
//   docker compose run --rm k6 run -e FLUSH=1 -e WARMUP=0s -e LABEL=cache-cold scenario-a-read.js
//
// Мікс запитів (одна ітерація = один запит + think time):
//   50% сторінка тайтлу (популярність за Ципфом: тайтл 1 найгарячіший) · 15% сезон · 20% каталог
//   з фільтрами · 10% тренди · 5% пошук за назвою.

import { API, buildOptions, describeEnvironment, discoverCatalog, get, monitor as mon, ok, pick, summarize, think, withEndpoints, zipf } from './lib/common.js';

const ENDPOINTS = ['title_page', 'season', 'catalog', 'trending', 'search'];

export const options = withEndpoints(buildOptions({ cacheable: true }), ENDPOINTS);

// Фіксований набір фільтрів каталогу: реальні користувачі клацають однакові «полиці».
const CATALOG_QUERIES = [
  'type=series&sort=-year',
  'type=movie&sort=-year',
  'sort=name',
  'genre=drama&sort=-year',
  'genre=crime',
  'genre=sci-fi',
  'type=series&genre=drama',
  'year=2019',
  'sort=-created&limit=10',
  'type=movie&limit=5',
];
const SEARCH = ['br', 'ch', 'the', 'чорн', 'ber', 'in', 'ma', 'sh'];

export function setup() {
  return { env: describeEnvironment(), catalog: discoverCatalog() };
}

export default function (data) {
  const { catalog } = data;
  const r = Math.random();
  if (r < 0.5) {
    ok(get(`${API}/titles/${zipf(catalog.titles)}`, 'title_page'), 'title_page');
  } else if (r < 0.65) {
    const s = zipf(catalog.series);
    ok(get(`${API}/titles/${s.id}/seasons/${pick(s.seasons)}`, 'season'), 'season');
  } else if (r < 0.85) {
    ok(get(`${API}/titles?${pick(CATALOG_QUERIES)}`, 'catalog'), 'catalog');
  } else if (r < 0.95) {
    ok(get(`${API}/trending?days=${pick([1, 7, 30])}&limit=10`, 'trending'), 'trending');
  } else {
    ok(get(`${API}/titles?q=${encodeURIComponent(pick(SEARCH))}`, 'search'), 'search');
  }
  think();
}

export function monitor() {
  mon();
}

export function handleSummary(data) {
  return summarize(data, 'a', 'Scenario A — Read-Intensive', ENDPOINTS);
}

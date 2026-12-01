// ЛР5 · Scenario C — Complex Workflow: наскрізний шлях глядача в «ніч прем'єри» (розділ 4 README).
// Ресурсний профіль: усе разом — кеш (каталог, сторінка, тренди), сесія в Redis на кожен
// запит з токеном, обчислення прогресу (COUNT по серіях), транзакція запису з advisory-lock.
//
//   docker compose run --rm k6 run scenario-c-workflow.js
//
// Одна ітерація = одна «сесія» користувача (7 запитів):
//   1. каталог серіалів → 2. сторінка серіалу → 3. мій прогрес (наступна серія)
//   → 4. сезон із цією серією → 5. відмітити серію (запис) → 6. тренди → 7. моя статистика (кожна 5-та).
//   Якщо серіал уже переглянуто — 5. прибрати його зі списку (теж запис), щоб наступного разу почати знову.

import exec from 'k6/execution';
import { group } from 'k6';

import { API, USERS, buildOptions, describeEnvironment, discoverCatalog, ensureUsers, get, monitor as mon, ok, send, summarize, think, withEndpoints, zipf } from './lib/common.js';

const ENDPOINTS = ['c1_catalog', 'c2_title_page', 'c3_progress', 'c4_season', 'c5_watch', 'c5_reset', 'c6_trending', 'c7_my_stats'];

export const options = withEndpoints(buildOptions({ cacheable: true }), ENDPOINTS);

export function setup() {
  return { env: describeEnvironment(), catalog: discoverCatalog(), tokens: ensureUsers(USERS) };
}

export default function (data) {
  const { catalog, tokens } = data;
  const token = tokens[(exec.vu.idInTest - 1) % tokens.length];
  const series = zipf(catalog.series);

  group('1 catalog', () => ok(get(`${API}/titles?type=series&sort=-year`, 'c1_catalog'), 'c1_catalog'));
  group('2 title page', () => ok(get(`${API}/titles/${series.id}`, 'c2_title_page'), 'c2_title_page'));

  let next = null;
  group('3 progress', () => {
    const res = get(`${API}/me/titles/${series.id}/progress`, 'c3_progress', { token });
    if (ok(res, 'c3_progress')) next = res.json('next_episode');
  });

  if (next) {
    group('4 season', () => ok(get(`${API}/titles/${series.id}/seasons/${next.season_number}`, 'c4_season'), 'c4_season'));
    group('5 watch', () => {
      const res = send('POST', `${API}/me/episodes/${next.episode_id}/watch`, undefined, 'c5_watch', { token, expected: [200, 201] });
      ok(res, 'c5_watch', [200, 201]);
    });
  } else {
    group('5 reset', () => {
      const res = send('DELETE', `${API}/me/titles/${series.id}`, undefined, 'c5_reset', { token, expected: [204, 404] });
      ok(res, 'c5_reset', [204, 404]);
    });
  }

  group('6 trending', () => ok(get(`${API}/trending?days=1&limit=10`, 'c6_trending'), 'c6_trending'));
  if (exec.vu.iterationInScenario % 5 === 0) {
    group('7 my stats', () => ok(get(`${API}/me/stats`, 'c7_my_stats', { token }), 'c7_my_stats'));
  }
  think();
}

export function monitor() {
  mon();
}

export function handleSummary(data) {
  return summarize(data, 'c', 'Scenario C — Complex Workflow', ENDPOINTS);
}

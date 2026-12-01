// ЛР5 · Scenario B — Write-Intensive: потік відміток серій, оцінок і нових тайтлів.
// Ресурсний профіль: транзакції PostgreSQL (fsync WAL на кожен COMMIT), advisory-lock
// (user, title), пул з'єднань, інвалідація кешу після кожного запису.
//
//   docker compose run --rm k6 run scenario-b-write.js
//
// Кожен VU — окремий тестовий користувач lt5_uNNN (створюються в setup, повторно використовуються).
// Мікс операцій (одна ітерація = одна операція запису + think time):
//   50% відмітити серію (POST /me/episodes/{id}/watch) · 20% зняти відмітку (DELETE, 404 — очікувано)
//   25% поставити оцінку (PUT /me/titles/{id}) · 5% створити новий тайтл (POST /titles).
// Створені тайтли (назва lt5-…) видаляються в teardown, щоб не засмічувати каталог.

import exec from 'k6/execution';
import http from 'k6/http';

import { API, USERS, buildOptions, describeEnvironment, discoverCatalog, ensureUsers, monitor as mon, ok, p, pick, send, summarize, think, withEndpoints, zipf } from './lib/common.js';

const ENDPOINTS = ['watch', 'unwatch', 'rate', 'create_title'];
const RUN = String(Date.now()).slice(-7);

export const options = withEndpoints(buildOptions({ cacheable: false }), ENDPOINTS);

export function setup() {
  return { env: describeEnvironment(), catalog: discoverCatalog(), tokens: ensureUsers(USERS), run: RUN };
}

export default function (data) {
  const { catalog, tokens } = data;
  const token = tokens[(exec.vu.idInTest - 1) % tokens.length];
  const r = Math.random();
  if (r < 0.5) {
    const s = zipf(catalog.series);
    const res = send('POST', `${API}/me/episodes/${pick(s.episodes)}/watch`, undefined, 'watch', { token, expected: [200, 201] });
    ok(res, 'watch', [200, 201]);
  } else if (r < 0.7) {
    const s = zipf(catalog.series);
    const res = send('DELETE', `${API}/me/episodes/${pick(s.episodes)}/watch`, undefined, 'unwatch', { token, expected: [200, 404] });
    ok(res, 'unwatch', [200, 404]);
  } else if (r < 0.95) {
    const body = { status: Math.random() < 0.6 ? 'watching' : 'completed', rating: 1 + Math.floor(Math.random() * 10) };
    const res = send('PUT', `${API}/me/titles/${zipf(catalog.titles)}`, body, 'rate', { token, expected: [200, 201] });
    ok(res, 'rate', [200, 201]);
  } else {
    const body = {
      type: 'movie',
      name: `lt5-${data.run}-${exec.vu.idInTest}-${exec.vu.iterationInScenario}`,
      year: 2000 + Math.floor(Math.random() * 27),
      genres: [pick(['drama', 'comedy', 'thriller', 'sci-fi'])],
      runtime_minutes: 90 + Math.floor(Math.random() * 60),
    };
    ok(send('POST', `${API}/titles`, body, 'create_title', { expected: [201] }), 'create_title', [201]);
  }
  think();
}

export function teardown(data) {
  // Прибрати тайтли, створені під час тесту (DELETE каскадно, кеш інвалідується сервісом).
  let removed = 0;
  for (let round = 0; round < 500; round++) {
    const page = http.get(`${API}/titles?q=lt5-${data.run}&limit=100`, p('cleanup'));
    const items = page.status === 200 ? page.json('items') : [];
    if (!items.length) break;
    const responses = http.batch(items.map((t) => ({ method: 'DELETE', url: `${API}/titles/${t.id}`, params: p('cleanup', { expected: [204, 404] }) })));
    removed += responses.filter((x) => x.status === 204).length;
  }
  console.log(`teardown: видалено тестових тайтлів: ${removed}`);
}

export function monitor() {
  mon();
}

export function handleSummary(data) {
  return summarize(data, 'b', 'Scenario B — Write-Intensive', ENDPOINTS);
}

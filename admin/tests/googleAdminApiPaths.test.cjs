const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

/**
 * Regression guard for the Google Merchant admin 404.
 *
 * The admin `api` helper (src/lib/api.ts) does `fetch('/api' + path)`, and
 * next.config.js rewrites `/api/:path*` -> `${API_URL}/api/v1/admin/:path*`.
 * The `/admin` segment is supplied by the REWRITE, not by the caller.
 *
 * Passing '/admin/channels/google/status' produced the browser URL
 * `/api/admin/channels/google/status`, which the rewrite turned into
 * `/api/v1/admin/admin/channels/google/status` -> 404. Every Google admin call
 * must therefore omit the leading `/admin`.
 */
const ROOT = path.join(__dirname, '..');
const GOOGLE_DIR = path.join(ROOT, 'src', 'app', 'export', 'google');
const apiCallRe = /api\.(?:get|post|put|delete)(?:<[^>]*>)?\(\s*[`']([^`']+)/g;

const googlePages = () =>
  fs
    .readdirSync(GOOGLE_DIR, { recursive: true })
    .filter((f) => String(f).endsWith('.tsx'))
    .map((f) => path.join(GOOGLE_DIR, String(f)));

const allCalls = () =>
  googlePages()
    .flatMap((f) => [...fs.readFileSync(f, 'utf8').matchAll(apiCallRe)].map((m) => m[1]))
    // Normalise: drop any query string and any template placeholder
    // (e.g. `/taxonomy/preview${q}` -> `/taxonomy/preview`).
    .map((p) => p.split('?')[0].replace(/\$\{[^}]*\}/g, ''));

// What backend/app/api/admin/channels_google.py actually registers, mounted
// under the admin router (prefix /admin) and the app (prefix /api/v1).
const REGISTERED = new Set([
  '/api/v1/admin/channels/google/status',
  '/api/v1/admin/channels/google/diagnostics',
  '/api/v1/admin/channels/google/generate-feed',
  '/api/v1/admin/channels/google/issues',
  '/api/v1/admin/channels/google/taxonomy/preview',
  '/api/v1/admin/channels/google/taxonomy/import',
]);

test('Google admin pages exist', () => {
  const names = fs.readdirSync(GOOGLE_DIR, { recursive: true }).map(String);
  for (const p of ['page.tsx']) assert.ok(names.includes(p), `${p} missing`);
  for (const p of ['settings', 'history', 'mapping']) {
    assert.ok(names.some((n) => n.includes(p)), `${p} page missing`);
  }
});

test('no Google admin call passes a leading /admin (the double-prefix 404)', () => {
  const offenders = googlePages()
    .flatMap((f) =>
      [...fs.readFileSync(f, 'utf8').matchAll(apiCallRe)]
        .filter((m) => m[1].split('?')[0].startsWith('/admin/'))
        .map((m) => `${path.relative(ROOT, f)}: ${m[1]}`),
    );
  assert.deepEqual(
    offenders,
    [],
    'api.*() must NOT include /admin — next.config.js adds it:\n' + offenders.join('\n'),
  );
});

test('the rewrite supplies exactly one /admin segment', () => {
  const cfg = fs.readFileSync(path.join(ROOT, 'next.config.js'), 'utf8');
  assert.match(
    cfg,
    /source:\s*'\/api\/:path\*'[\s\S]{0,120}destination:\s*`\$\{API_URL\}\/api\/v1\/admin\/:path\*`/,
    'admin rewrite must map /api/:path* -> /api/v1/admin/:path*',
  );
});

test('every Google channel call rewrites to a registered backend route', () => {
  // The exact resolution that used to 404:
  //   '/channels/google/status'
  //     -> browser '/api/channels/google/status'
  //     -> backend  '/api/v1/admin/channels/google/status'
  //
  // Scoped to the Google channel router. Other calls in these pages
  // (/automation/*, /export/channels/*) are served by different admin routers
  // and are covered by the "no leading /admin" test above.
  const calls = allCalls().filter((c) => c.startsWith('/channels/google/'));
  assert.ok(calls.length > 0, 'no /channels/google/* calls found');

  for (const call of calls) {
    const browserUrl = '/api' + call;
    const backendRoute = browserUrl.replace(/^\/api/, '/api/v1/admin');
    assert.ok(
      REGISTERED.has(backendRoute),
      `${call} rewrites to ${backendRoute}, which the backend does not register`,
    );
    // The historical bug: a leading /admin produced /api/v1/admin/admin/...
    assert.ok(
      !backendRoute.includes('/admin/admin/'),
      `${call} would produce a doubled /admin/admin segment`,
    );
  }
});

test('the five Google channel calls the UI actually makes are present', () => {
  const calls = allCalls();
  for (const required of [
    '/channels/google/status',
    '/channels/google/diagnostics',
    '/channels/google/generate-feed',
    '/channels/google/taxonomy/preview',
    '/channels/google/taxonomy/import',
  ]) {
    assert.ok(calls.includes(required), `expected a call to ${required}`);
  }
});

test('the status endpoint the UI loads is covered', () => {
  assert.ok(
    allCalls().includes('/channels/google/status'),
    'the overview page must call /channels/google/status',
  );
});

/**
 * End-to-end tests for the module-level `SITE_URL` resolution.
 *
 * `resolveSiteUrl()` is unit tested in `siteUrl.test.cjs`. This file covers the
 * behaviour that actually matters for the deployment: the module-level
 * constant, evaluated at import time inside a real `NODE_ENV=production`
 * process — which is what `next build` and `next start` do.
 *
 * Each case runs in a child process with a controlled environment, because
 * `SITE_URL` is computed once at module load and cannot be re-evaluated in
 * place.
 *
 * This is the guard for the audit finding that a missing/incorrect
 * `NEXT_PUBLIC_SITE_URL` silently produced `http://localhost:3000` in
 * canonical, og:url, Product `offers.url` and sitemap `<loc>`.
 */
const assert = require('node:assert/strict');
const test = require('node:test');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const { SRC } = require('./helpers/loadTs.cjs');

const PROD = 'https://gadgeto.com.ua';
const LOADER = path.join(SRC, '..', 'tests', 'helpers', 'loadTs.cjs');
const SITE_MODULE = path.join(SRC, 'lib', 'site.ts');
const ROBOTS_MODULE = path.join(SRC, 'app', 'robots.ts');

/** Load the real modules in a child process and return their observable state. */
function evaluate({ nodeEnv, siteUrl, modules }) {
  const script = `
    const { load } = require(${JSON.stringify(LOADER)});
    const out = {};
    ${modules
      .map(
        (m) => `try {
      out[${JSON.stringify(m)}] = (() => {
        const mod = load(${JSON.stringify(m)});
        return {
          SITE_URL: mod.SITE_URL,
          productPath: mod.absoluteUrl ? mod.absoluteUrl('/product/abc') : null,
          cdnImage: mod.absoluteUrl ? mod.absoluteUrl('https://cdn.example/i.jpg') : null,
          emptyPath: mod.absoluteUrl ? mod.absoluteUrl('') : null,
          robotsSitemap: typeof mod.default === 'function' ? mod.default().sitemap : null,
        };
      })();
    } catch (e) { out[${JSON.stringify(m)}] = { threw: String(e.message) }; }`,
      )
      .join('\n')}
    process.stdout.write(JSON.stringify(out));
  `;

  const env = { ...process.env, NODE_ENV: nodeEnv };
  // Deleting the key entirely models "variable not set in the deployment".

// ── Production: the hard requirements ────────────────────────────────────────

test('production build FAILS when NEXT_PUBLIC_SITE_URL is missing', () => {
  const result = evaluate({ nodeEnv: 'production', siteUrl: undefined, modules: [SITE_MODULE] });
  assert.match(result[SITE_MODULE].threw, /NEXT_PUBLIC_SITE_URL is required in production/);
});

test('production build FAILS when NEXT_PUBLIC_SITE_URL points at localhost', () => {
  for (const bad of [
    'http://localhost:3000',
    'https://localhost',
    'http://127.0.0.1:3000',
    'http://0.0.0.0:3000',
    'http://[::1]:3000',
    'http://frontend:3000',
    'http://store.internal',
  ]) {
    const result = evaluate({ nodeEnv: 'production', siteUrl: bad, modules: [SITE_MODULE] });
    assert.ok(
      result[SITE_MODULE].threw,
      `production with ${bad} must refuse to load, got ${JSON.stringify(result[SITE_MODULE])}`,
    );
  }
});

test('production with the public origin resolves it, with no localhost anywhere', () => {
  const result = evaluate({ nodeEnv: 'production', siteUrl: PROD, modules: [SITE_MODULE] });
  const { SITE_URL: siteUrl, productPath, cdnImage, emptyPath } = result[SITE_MODULE];

  assert.equal(siteUrl, PROD, 'SITE_URL must be the public origin');
  assert.equal(productPath, `${PROD}/product/abc`, 'absoluteUrl must root at the public origin');
  assert.equal(cdnImage, 'https://cdn.example/i.jpg', 'absolute CDN URLs pass through');
  assert.equal(emptyPath, '');

  // The specific strings the audit flagged.
  for (const value of [siteUrl, productPath]) {
    assert.ok(!value.includes('localhost'), `must not contain localhost: ${value}`);
    assert.ok(!value.includes('127.0.0.1'), `must not contain a loopback IP: ${value}`);
    assert.ok(value.startsWith('https://'), `must be https in production: ${value}`);
  }
});

test('production robots.txt advertises the production sitemap, not localhost', () => {
  const result = evaluate({
    nodeEnv: 'production',
    siteUrl: PROD,
    modules: [SITE_MODULE, ROBOTS_MODULE],
  });

  const { SITE_URL: siteUrl, robotsSitemap } = result[ROBOTS_MODULE];

  assert.equal(siteUrl, PROD);
  assert.equal(robotsSitemap, `${PROD}/sitemap.xml`);
  assert.ok(!robotsSitemap.includes('localhost'));
});

// ── Development: must keep working with zero configuration ───────────────────

test('development with no configuration falls back to localhost', () => {
  const result = evaluate({ nodeEnv: 'development', siteUrl: undefined, modules: [SITE_MODULE] });

  assert.equal(result[SITE_MODULE].SITE_URL, 'http://localhost:3000');
  assert.equal(result[SITE_MODULE].productPath, 'http://localhost:3000/product/abc');
});

test('development with an explicit localhost origin still loads', () => {
  const result = evaluate({
    nodeEnv: 'development',
    siteUrl: 'http://localhost:3000',
    modules: [SITE_MODULE],
  });

  assert.equal(result[SITE_MODULE].SITE_URL, 'http://localhost:3000');
});

test('an unset NODE_ENV (plain `node`) behaves like development', () => {
  const env = { ...process.env };
  delete env.NODE_ENV;
  delete env.NEXT_PUBLIC_SITE_URL;

  const script = `
    const { load } = require(${JSON.stringify(LOADER)});
    process.stdout.write(JSON.stringify({ SITE_URL: load(${JSON.stringify(SITE_MODULE)}).SITE_URL }));
  `;
  const out = JSON.parse(execFileSync(process.execPath, ['-e', script], { env, encoding: 'utf8' }));
  assert.equal(out.SITE_URL, 'http://localhost:3000');
});

// ── Trailing-slash hygiene ──────────────────────────────────────────────────

test('a trailing slash in the configured origin never reaches SITE_URL', () => {
  for (const configured of [`${PROD}/`, `${PROD}///`]) {
    const result = evaluate({ nodeEnv: 'production', siteUrl: configured, modules: [SITE_MODULE] });
    assert.equal(result[SITE_MODULE].SITE_URL, PROD);
    // No double slash when joined with a path.
    assert.ok(!result[SITE_MODULE].productPath.includes('.ua//'));
  }
});

  if (siteUrl === undefined) delete env.NEXT_PUBLIC_SITE_URL;
  else env.NEXT_PUBLIC_SITE_URL = siteUrl;

  return JSON.parse(execFileSync(process.execPath, ['-e', script], { env, encoding: 'utf8' }));
}

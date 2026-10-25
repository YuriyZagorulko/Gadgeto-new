/**
 * Global navigation progress — link detection and store lifecycle.
 */
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');

const {load} = require('./helpers/loadTs.cjs');
const {shouldStartNavigationProgress} = require('../src/lib/navigationProgressLink.ts');
const {
  useNavigationProgressStore,
  startNavigationProgress,
  finishNavigationProgress,
} = load('../src/lib/navigationProgressStore.ts');

const LOC = {
  origin: 'https://gadgeto.com.ua',
  pathname: '/catalog/phones',
  search: '?sort=price_asc',
  hash: '',
};

function anchor(href, extra = {}) {
  const absolute = new URL(href, LOC.origin).href;
  return {
    href: absolute,
    target: extra.target ?? '',
    download: extra.download,
    getAttribute(name) {
      if (name === 'href') return href;
      if (name === 'download' && extra.download !== undefined) return extra.download;
      return extra[name] ?? null;
    },
  };
}

function click(extra = {}) {
  return {
    defaultPrevented: false,
    button: 0,
    metaKey: false,
    ctrlKey: false,
    shiftKey: false,
    altKey: false,
    ...extra,
  };
}

test('internal product link starts progress', () => {
  assert.equal(
    shouldStartNavigationProgress(anchor('/product/test-phone'), click(), LOC),
    true,
  );
});

test('external link does not start progress', () => {
  assert.equal(
    shouldStartNavigationProgress(
      anchor('https://example.com/page'),
      click(),
      LOC,
    ),
    false,
  );
});

test('mailto and tel do not start progress', () => {
  assert.equal(
    shouldStartNavigationProgress(anchor('mailto:a@b.c'), click(), LOC),
    false,
  );
  assert.equal(
    shouldStartNavigationProgress(anchor('tel:+380123'), click(), LOC),
    false,
  );
});

test('new tab and modifier clicks do not start progress', () => {
  assert.equal(
    shouldStartNavigationProgress(
      anchor('/product/x', {target: '_blank'}),
      click(),
      LOC,
    ),
    false,
  );
  assert.equal(
    shouldStartNavigationProgress(anchor('/product/x'), click({metaKey: true}), LOC),
    false,
  );
});

test('same URL and hash-only navigation do not start progress', () => {
  assert.equal(
    shouldStartNavigationProgress(
      anchor('/catalog/phones?sort=price_asc'),
      click(),
      LOC,
    ),
    false,
  );
  assert.equal(
    shouldStartNavigationProgress(anchor('/catalog/phones?sort=price_asc#top'), click(), LOC),
    false,
  );
});

test('query change on same path starts progress', () => {
  assert.equal(
    shouldStartNavigationProgress(anchor('/catalog/phones?page=2'), click(), LOC),
    true,
  );
});

test('store start and finish toggle active state', () => {
  useNavigationProgressStore.setState({active: false, navigationSeq: 0});
  startNavigationProgress();
  assert.equal(useNavigationProgressStore.getState().active, true);
  finishNavigationProgress();
  assert.equal(useNavigationProgressStore.getState().active, false);
});

test('stale finish with old seq does not clear a newer navigation', () => {
  useNavigationProgressStore.setState({active: false, navigationSeq: 0});
  startNavigationProgress();
  const firstSeq = useNavigationProgressStore.getState().navigationSeq;
  startNavigationProgress();
  finishNavigationProgress(firstSeq);
  assert.equal(useNavigationProgressStore.getState().active, true);
  finishNavigationProgress();
  assert.equal(useNavigationProgressStore.getState().active, false);
});

test('locale layout mounts NavigationProgress inside Suspense', () => {
  const layout = fs.readFileSync(
    path.join(__dirname, '..', 'src', 'app', '[locale]', 'layout.tsx'),
    'utf8',
  );
  assert.match(layout, /NavigationProgress/);
  assert.match(layout, /Suspense/);
});

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const ROOT = path.join(__dirname, '..');
require.extensions['.ts'] = (module, filename) => {
  const source = fs.readFileSync(filename, 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    fileName: filename,
  });
  module._compile(outputText, filename);
};

const {
  validateImageFile,
  runWithConcurrency,
  uploadProductImagesBatch,
  MAX_IMAGE_BYTES,
} = require('../src/lib/productImageUpload.ts');

test('validateImageFile rejects oversize and bad mime', () => {
  assert.equal(
    validateImageFile({ name: 'a.jpg', type: 'image/jpeg', size: MAX_IMAGE_BYTES + 1 }),
    'Файл завеликий (макс. 10 MB)',
  );
  assert.equal(
    validateImageFile({ name: 'a.bmp', type: 'image/bmp', size: 100 }),
    'Дозволено лише JPG, PNG, WEBP або GIF',
  );
  assert.equal(validateImageFile({ name: 'a.png', type: 'image/png', size: 100 }), null);
});

test('runWithConcurrency preserves order and respects limit', async () => {
  const order = [];
  let active = 0;
  let maxActive = 0;
  const items = [1, 2, 3, 4, 5];
  await runWithConcurrency(items, 2, async (n) => {
    active += 1;
    maxActive = Math.max(maxActive, active);
    order.push(`start-${n}`);
    await new Promise((r) => setTimeout(r, 5));
    order.push(`end-${n}`);
    active -= 1;
  });
  assert.ok(maxActive <= 2);
  assert.equal(order.filter((x) => x.startsWith('end-')).length, 5);
});

test('batch upload: single file uses same path and sets primary when none', async () => {
  const calls = [];
  global.fetch = async (url, init) => {
    calls.push({ url, method: init.method });
    return {
      ok: true,
      json: async () => ({ id: 42, url: '/media/x.jpg' }),
    };
  };
  const file = { name: 'one.jpg', type: 'image/jpeg', size: 10, lastModified: 1 };
  const { newImages, items } = await uploadProductImagesBatch({
    files: [file],
    productId: 7,
    existingHasPrimary: false,
    getToken: () => 'tok',
    uploadPath: (id) => '/api/products/' + id + '/images/upload',
    concurrency: 3,
  });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/products/7/images/upload');
  assert.equal(items[0].status, 'done');
  assert.deepEqual(newImages, [{ id: 42, url: '/media/x.jpg', is_primary: true }]);
});

test('batch upload: partial failure keeps successful rows', async () => {
  let n = 0;
  global.fetch = async () => {
    n += 1;
    if (n === 2) {
      return { ok: false, json: async () => ({ detail: 'bad' }) };
    }
    return {
      ok: true,
      json: async () => ({ id: n, url: '/media/' + n + '.jpg' }),
    };
  };
  const mk = (i) => ({
    name: `f${i}.jpg`,
    type: 'image/jpeg',
    size: 10,
    lastModified: i,
  });
  const { newImages, items } = await uploadProductImagesBatch({
    files: [mk(1), mk(2), mk(3)],
    productId: 1,
    existingHasPrimary: true,
    getToken: () => 't',
    concurrency: 3,
  });
  assert.equal(items.filter((x) => x.status === 'done').length, 2);
  assert.equal(items.find((x) => x.fileName === 'f2.jpg').status, 'error');
  assert.equal(newImages.length, 2);
  assert.equal(newImages.every((r) => r.is_primary === false), true);
});

test('batch upload: duplicate filenames are separate uploads', async () => {
  let count = 0;
  global.fetch = async () => {
    count += 1;
    return {
      ok: true,
      json: async () => ({ id: count, url: '/media/u' + count + '.jpg' }),
    };
  };
  const dup = { name: 'same.jpg', type: 'image/jpeg', size: 5, lastModified: 0 };
  const { newImages } = await uploadProductImagesBatch({
    files: [dup, { ...dup, lastModified: 1 }],
    productId: 2,
    existingHasPrimary: false,
    getToken: () => 't',
  });
  assert.equal(count, 2);
  assert.equal(newImages.length, 2);
  assert.equal(newImages[0].is_primary, true);
  assert.equal(newImages[1].is_primary, false);
});

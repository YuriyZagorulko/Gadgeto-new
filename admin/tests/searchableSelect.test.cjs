const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

require.extensions['.ts'] = (module, filename) => {
  const source = fs.readFileSync(filename, 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.React },
    fileName: filename,
  });
  module._compile(outputText, filename);
};

// Pure filter logic mirrored from SearchableSelect (client mode).
function filterOptions(options, search) {
  const q = search.trim().toLowerCase();
  if (!q) return options;
  return options.filter((o) => o.name.toLowerCase().includes(q));
}

test('filterOptions matches partial attribute names', () => {
  const opts = [
    { id: 1, name: 'Довжина' },
    { id: 2, name: 'Колір' },
    { id: 3, name: 'Розмір одягу' },
  ];
  assert.deepEqual(filterOptions(opts, 'кол').map((o) => o.id), [2]);
  assert.deepEqual(filterOptions(opts, 'роз').map((o) => o.id), [3]);
  assert.equal(filterOptions(opts, 'дов').length, 1);
});

test('filterOptions empty search returns full list', () => {
  const opts = [{ id: 1, name: 'A' }];
  assert.equal(filterOptions(opts, '').length, 1);
  assert.equal(filterOptions(opts, '   ').length, 1);
});

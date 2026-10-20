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
  validateEmailInput,
  normalizeRecipientList,
  canSendNotifications,
} = require('../src/lib/notificationSettings.ts');

test('validateEmailInput accepts common addresses', () => {
  assert.equal(validateEmailInput('ops@example.com'), null);
  assert.equal(validateEmailInput('  Ops@Example.COM  '), null);
});

test('validateEmailInput rejects invalid addresses', () => {
  assert.ok(validateEmailInput(''));
  assert.ok(validateEmailInput('not-an-email'));
});

test('normalizeRecipientList dedupes case-insensitively', () => {
  const list = normalizeRecipientList(['A@example.com', 'b@example.com']);
  assert.deepEqual(list, ['a@example.com', 'b@example.com']);
  assert.throws(() => normalizeRecipientList(['a@example.com', 'A@example.com']));
});

test('canSendNotifications requires enabled event and recipients', () => {
  assert.equal(canSendNotifications({
    events: { new_order: { enabled: false } },
    recipients: ['a@example.com'],
  }), false);
  assert.equal(canSendNotifications({
    events: { new_order: { enabled: true } },
    recipients: [],
  }), false);
  assert.equal(canSendNotifications({
    events: { new_order: { enabled: true } },
    recipients: ['a@example.com'],
  }), true);
});

const page = fs.readFileSync(
  path.join(ROOT, 'src/app/settings/notifications/page.tsx'),
  'utf8',
);

test('notifications page loads and saves via admin API', () => {
  assert.match(page, /\/notifications\/settings/);
  assert.match(page, /Нове замовлення/);
  assert.match(page, /api\.put/);
});

const shell = fs.readFileSync(
  path.join(ROOT, 'src/components/AppShell.tsx'),
  'utf8',
);

test('nav includes Sповіщення under settings', () => {
  assert.match(shell, /\/settings\/notifications/);
  assert.match(shell, /Сповіщення/);
});

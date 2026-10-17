/**
 * Static checks for the customer cabinet (account / orders / settings).
 *
 * Pure i18n and API-client assertions; the frontend has no React testing
 * library, so pages are asserted by static source inspection.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const MESSAGES = JSON.parse(
  fs.readFileSync(path.join(__dirname, '../messages/uk.json'), 'utf8'),
);

test('account sidebar keys exist in uk.json', () => {
  const sidebar = MESSAGES.sidebar;
  assert.equal(sidebar.myAccount, 'Мій акаунт');
  assert.equal(sidebar.myOrders, 'Мої замовлення');
  assert.equal(sidebar.settings, 'Налаштування');
  assert.equal(sidebar.logout, 'Вийти');
});

test('account orders keys exist in uk.json', () => {
  const orders = MESSAGES.orders;
  assert.equal(orders.title, 'Мої замовлення');
  assert.equal(orders.empty, 'У вас ще немає замовлень.');
  assert.equal(orders.number, 'Номер');
  assert.equal(orders.date, 'Дата');
  assert.equal(orders.status, 'Статус');
  assert.equal(orders.total, 'Сума');
  assert.equal(orders.items, 'Товари');
});

test('account settings keys exist in uk.json', () => {
  const settings = MESSAGES.settings;
  assert.equal(settings.title, 'Налаштування');
  assert.equal(settings.name, 'Ім\'я та прізвище');
  assert.equal(settings.phone, 'Телефон');
  assert.equal(settings.email, 'Електронна пошта');
  assert.equal(settings.save, 'Зберегти');
  assert.equal(settings.saved, 'Профіль оновлено');
});

test('account page keeps profile info and drops the orders block', () => {
  const page = fs.readFileSync(
    path.join(__dirname, '../src/app/[locale]/account/page.tsx'),
    'utf8',
  );
  assert.match(page, /getMe/);
  assert.match(page, /t\('name'\)/);
  assert.match(page, /t\('email'\)/);
  assert.match(page, /t\('phone'\)/);
  // The orders summary block must NOT be rendered on the profile page.
  assert.ok(!page.includes('t(\'orders\')'), 'orders block removed from account page');
  assert.ok(!/Вийти/.test(page) || !page.includes('handleLogout'), 'logout moved to sidebar');
});

test('orders page exists and uses the orders API', () => {
  const page = fs.readFileSync(
    path.join(__dirname, '../src/app/[locale]/account/orders/page.tsx'),
    'utf8',
  );
  assert.match(page, /getOrders/);
  assert.match(page, /t\('title'\)/);
  assert.match(page, /t\('empty'\)/);
  assert.match(page, /t\('number'/);
  assert.match(page, /t\('date'/);
  assert.match(page, /t\('status'/);
  assert.match(page, /t\('total'/);
  assert.match(page, /t\('items'/);
});

test('settings page exists with editable name/phone and read-only email', () => {
  const page = fs.readFileSync(
    path.join(__dirname, '../src/app/[locale]/account/settings/page.tsx'),
    'utf8',
  );
  assert.match(page, /readOnly/);
  assert.match(page, /aria-readonly/);
  assert.match(page, /updateMe/);
  assert.match(page, /getMe/);
  assert.match(page, /t\('name'/);
  assert.match(page, /t\('phone'/);
  assert.match(page, /t\('email'/);
});

test('api client exposes updateMe and getOrders with token param', () => {
  const api = fs.readFileSync(path.join(__dirname, '../src/lib/api.ts'), 'utf8');
  assert.match(api, /export async function updateMe/);
  assert.match(api, /method: "PATCH"/);
  assert.match(api, /\/auth\/me"/);
  assert.match(api, /export async function getOrders/);
  assert.match(api, /localStorage\.getItem\("auth_token"\)/);
});

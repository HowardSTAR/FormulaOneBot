// Local browser checks. All product API calls use fixtures.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');

const base = process.env.FIRST_VISIT_UI_URL || 'http://127.0.0.1:5174';
const race = {
  status: 'ok', season: 2026, round: 23, event_name: 'Abu Dhabi Grand Prix', location: 'Yas Marina',
  country: 'United Arab Emirates', race_start_utc: '2026-12-06T13:00:00Z',
  next_session_iso: '2026-12-04T09:00:00Z', next_session_name: 'Практика 1',
};
const profile = { id: 7, telegram_id: 700, role: 'user', display_name: 'Driver' };
const defaults = {
  companion_interest: null, telegram_linked: true, notification_channel: 'inbox',
  notification_topics: 0, reminder_sessions: 0, notifications_enabled: false,
};

async function check(browser, viewport, mode, colorScheme, scale = 1) {
  const page = await browser.newPage({ viewport, locale: 'ru-RU', timezoneId: 'Asia/Dubai',
    colorScheme, reducedMotion: 'reduce' });
  await page.clock.setFixedTime(new Date('2026-12-02T09:00:00Z'));
  if (mode === 'miniapp') {
    await page.addInitScript(() => {
      window.Telegram = { WebApp: { initData: 'fixture', platform: 'ios', colorScheme: 'dark',
        ready() {}, expand() {}, onEvent() {}, offEvent() {},
        safeAreaInset: { top: 30, left: 0, right: 0, bottom: 16 },
      } };
    });
    await page.route('**/vendor/telegram-web-app.js', route => route.fulfill({ contentType: 'application/javascript', body: '' }));
  }
  let preferences = { ...defaults };
  const writes = [];
  let language = 'ru';
  let failSave = mode === 'website' && viewport.width === 1440 && colorScheme === 'light';
  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/auth/me') return mode === 'guest' ? route.fulfill({ status: 401, json: {} }) : route.fulfill({ json: profile });
    if (path === '/api/admin/me') return route.fulfill({ json: { role: 'user' } });
    if (path === '/api/account/language') {
      if (request.method() === 'POST') language = request.postDataJSON().language;
      return route.fulfill({ json: { language } });
    }
    if (path === '/api/weekend-schedule') return route.fulfill({ json: { sessions: [{ name: 'Практика 1', utc_iso: race.next_session_iso }] } });
    if (path === '/api/next-race') return route.fulfill({ json: race });
    if (path === '/api/account/companion') {
      if (request.method() === 'POST') {
        const body = request.postDataJSON();
        writes.push(body);
        if (failSave) {
          failSave = false;
          return route.fulfill({ status: 503, json: { detail: 'Fixture error' } });
        }
        preferences = { ...preferences, companion_interest: body.interest, notification_channel: body.channel };
        return route.fulfill({ json: { status: 'ok' } });
      }
      return route.fulfill({ json: preferences });
    }
    if (path === '/api/season-schedule') return route.fulfill({ json: [] });
    return route.fulfill({ json: {} });
  });
  await page.goto(base);
  if (scale === 2) await page.addStyleTag({ content: 'html { font-size: 200% !important; }' });
  const guide = page.locator('.first-visit-setup');
  const content = page.locator('.app-content');
  const schedule = content.locator('.home-schedule > summary');
  await guide.getByRole('heading', { name: 'Ваш путеводитель по уик-энду' }).waitFor();
  assert.equal(await page.locator('dialog[open]').count(), 0);
  const checkLayout = async () => {
    const box = await guide.boundingBox();
    const preview = await content.boundingBox();
    const sideBySide = viewport.width >= 1200 || viewport.width >= 650 && viewport.width < 900 && viewport.height <= 500;
    assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= viewport.width + 1 && box.y + box.height <= viewport.height + 1, JSON.stringify(box));
    assert.ok(sideBySide ? preview.x + preview.width <= box.x + 1 : preview.y + preview.height <= box.y + 1, JSON.stringify({ box, preview }));
    const body = await guide.locator('.companion-body').evaluate(el => ({height: el.clientHeight, width: el.clientWidth, scrollWidth: el.scrollWidth}));
    assert.ok(body.height >= 28 && body.scrollWidth <= body.width + 1, JSON.stringify(body));
    assert.ok(await content.evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'Live page must fit its own column');
    if (viewport.width < 900) {
      const dock = await page.locator('.home-dock-nav').boundingBox();
      assert.ok(dock.y >= box.y + box.height && dock.y + dock.height <= viewport.height + 1, JSON.stringify({box, dock}));
    }
  };
  await checkLayout();
  await schedule.waitFor();
  assert.equal(await schedule.evaluate(el => getComputedStyle(el).outlineWidth), '2px');
  await schedule.click();
  await content.locator('.home-sessions time').first().waitFor();
  assert.match(await content.locator('.home-sessions time').first().innerText(), /13:00/);
  await schedule.click();
  if (process.env.FIRST_VISIT_SCREENSHOTS) await page.screenshot({ path: `${process.env.FIRST_VISIT_SCREENSHOTS}/guide-${mode}-${colorScheme}-${viewport.width}-${scale}-start.png` });
  const switchLanguage = viewport.width === 390 && scale === 1;
  if (switchLanguage) {
    await page.getByRole('button', { name: 'English', exact: true }).filter({ visible: true }).click();
    await guide.getByRole('heading', { name: 'Your race weekend guide' }).waitFor();
    await checkLayout();
  }
  await guide.getByRole('button', { name: switchLanguage ? 'Next' : 'Дальше', exact: true }).click();
  if (switchLanguage) {
    await page.locator('button[lang="ru"]').filter({ visible: true }).click();
    await guide.getByRole('heading', { name: 'Уведомления по вашему выбору' }).waitFor();
  }
  await checkLayout();
  const back = guide.getByRole('button', { name: 'Назад', exact: true });
  await back.focus();
  await page.keyboard.press('Enter');
  await guide.getByRole('heading', { name: 'Ваш путеводитель по уик-энду' }).waitFor();
  await guide.getByRole('button', { name: 'Дальше', exact: true }).click();
  if (mode === 'guest') {
    await guide.getByRole('link', { name: 'Войти для уведомлений' }).waitFor();
    if (scale === 2) {
      await guide.getByRole('button', { name: 'Закрыть знакомство' }).click();
    } else {
      await page.keyboard.press('Escape');
    }
    await guide.waitFor({ state: 'hidden' });
    assert.equal(writes.length, 0);
  } else {
    const channel = guide.getByRole('combobox', { name: 'Куда отправлять' });
    const colors = await channel.evaluate(el => ({
      input: getComputedStyle(el).backgroundColor,
      panel: getComputedStyle(el.closest('aside')).backgroundColor,
      scheme: getComputedStyle(el).colorScheme,
    }));
    assert.equal(colors.input, colors.panel);
    assert.equal(colors.scheme, colorScheme);
    const practice = guide.getByRole('checkbox', { name: 'Практики FP1–FP3' });
    assert.equal(await practice.isChecked(), false);
    await practice.check();
    if (process.env.FIRST_VISIT_SCREENSHOTS) await page.screenshot({ path: `${process.env.FIRST_VISIT_SCREENSHOTS}/guide-${mode}-${colorScheme}-${viewport.width}-${scale}-preferences.png` });
    const save = guide.getByRole('button', { name: 'Сохранить', exact: true });
    const retry = failSave;
    await save.click();
    if (retry) {
      await guide.getByRole('alert').waitFor();
      assert.equal(await practice.isChecked(), true);
      await save.click();
    }
    await page.waitForURL('**/season');
    const expected = { interest: 'weekend', channel: 'telegram', topics: 1, sessions: 5, sound: false };
    assert.deepEqual(writes, retry ? [expected, expected] : [expected]);
  }
  await guide.waitFor({ state: 'hidden' });
  assert.equal(await page.locator('html[data-onboarding-active="true"]').count(), 0);
  await page.goto(base);
  await page.locator('.app-content').waitFor();
  await page.waitForLoadState('networkidle');
  assert.equal(await guide.count(), 0);
  if (mode === 'guest' && scale === 1) {
    await page.locator('.home-dock-nav a[href="/menu"]').click();
    await page.getByRole('button', { name: 'Короткое знакомство', exact: true }).click();
    await page.waitForURL(base + '/');
    await guide.getByRole('heading', { name: 'Ваш путеводитель по уик-энду' }).waitFor();
    await guide.getByRole('button', { name: 'Закрыть знакомство' }).click();
    await guide.waitFor({ state: 'hidden' });
    await page.waitForFunction(() => document.getElementById('page-content') === document.activeElement);
  }
  await page.close();
  console.log(`${mode} ${viewport.width}×${viewport.height}: onboarding, persistence and layout verified (${colorScheme}, ${scale * 100}%)`);
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.FIRST_VISIT_CHROME || undefined, channel: process.env.BROWSER_CHANNEL || undefined });
  try {
    for (const theme of ['light', 'dark']) {
      for (const width of [320, 390, 399, 899, 900, 1199, 1200, 1440, 1920]) {
        await check(browser, { width, height: 900 }, width === 390 ? 'miniapp' : 'website', theme);
      }
    }
    await check(browser, { width: 390, height: 844 }, 'guest', 'light');
    await check(browser, { width: 390, height: 844 }, 'guest', 'dark', 2);
    await check(browser, { width: 1440, height: 900 }, 'website', 'light', 2);
    await check(browser, { width: 844, height: 390 }, 'miniapp', 'dark');

  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });

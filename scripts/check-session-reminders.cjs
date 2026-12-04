// Checks the real Settings route with local API fixtures. No deliveries are performed.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const base = process.env.SESSION_REMINDERS_URL || 'http://127.0.0.1:5173';
const output = process.env.SESSION_REMINDERS_SCREENSHOTS;
const now = new Date('2026-12-02T08:00:00Z');

(async () => {
  const browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL || 'chrome' });
  try {
    for (const [width, theme] of [[390, 'dark'], [1440, 'light']]) {
      const page = await browser.newPage({ viewport: { width, height: 900 }, colorScheme: theme, locale: 'ru-RU' });
      await page.clock.setFixedTime(now);
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      let settings = { timezone: 'Asia/Dubai', notify_before: 60, notify_before_minutes: [60],
        notifications_enabled: true, reminder_sessions: 31, notification_channel: 'telegram', telegram_linked: true };
      await page.route('**/api/**', async route => {
        const url = new URL(route.request().url());
        if (url.pathname === '/api/account/settings') {
          if (route.request().method() === 'POST') settings = { ...settings, ...route.request().postDataJSON() };
          return route.fulfill({ json: settings });
        }
        if (url.pathname === '/api/account/reminder-schedule') {
          return route.fulfill({ json: { push_enabled: false, sessions: [
            { kind: 'practice1', label: 'Практика 1', english: 'Practice 1', event: 'Abu Dhabi Grand Prix', start: '2026-12-04T09:00:00Z' },
            { kind: 'race', label: 'Гонка', english: 'Race', event: 'Abu Dhabi Grand Prix', start: '2026-12-06T13:00:00Z' },
          ] } });
        }
        if (url.pathname === '/api/account/language') return route.fulfill({ json: { language: 'ru' } });
        return route.fulfill({ json: { id: 10, telegram_id: 1, role: 'user', items: [] } });
      });
      await page.goto(`${base}/settings`);
      const preview = page.locator('.settings-next-reminder');
      await preview.getByText('Практика 1 · Abu Dhabi Grand Prix').waitFor();
      assert.match(await preview.innerText(), /13:00/);
      assert.match(await preview.innerText(), /12:00 · Telegram · Со звуком/i);
      const checks = page.locator('input[name="reminder_sessions"]');
      assert.equal(await checks.count(), 5);
      await checks.first().uncheck();
      await preview.getByText('Гонка · Abu Dhabi Grand Prix').waitFor();
      await page.getByText('Предпросмотр изменений', { exact: true }).waitFor();
      const save = page.getByRole('button', { name: 'Сохранить настройки' });
      await save.click();
      await page.getByRole('status').filter({ hasText: 'Настройки сохранены' }).waitFor();
      assert.equal(settings.reminder_sessions, 30);
      await page.reload();
      await preview.getByText('Гонка · Abu Dhabi Grand Prix').waitFor();
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      if (output) {
        await preview.scrollIntoViewIfNeeded();
        await page.screenshot({ path: `${output}/settings-${width}-${theme}.png` });
      }
      assert.deepEqual(errors, []);
      await page.close();
      console.log(`${width}px ${theme}: local time, channel, sound, draft and saved reminder verified`);
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });

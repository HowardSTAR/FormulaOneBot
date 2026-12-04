// Isolated design fixture: fetches, accounts and message delivery are local mocks.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const { mkdirSync } = require('node:fs');
const { execFileSync } = require('node:child_process');
const { join } = require('node:path');
const base = process.env.HELP_UI_URL || 'http://127.0.0.1:5173';
const output = process.env.HELP_UI_OUTPUT || '.tmp/help-design';
const fixture = `${base}/tests/home-design-preview.html`;
mkdirSync(output, { recursive: true });
const noOverflow = page => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1);
(async () => {
  const browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL || 'chrome', headless: true });
  try {
    for (const theme of ['light', 'dark']) {
      for (const width of [320, 390, 759, 760, 1199, 1200, 1440]) {
        const page = await browser.newPage({ viewport: { width, height: 900 }, reducedMotion: 'reduce' });
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        await page.goto(`${fixture}?page=contact-admin&theme=${theme}&state=contact-error`);
        await page.getByRole('heading', { name: 'Обратная связь', exact: true }).waitFor();
        assert.ok(await noOverflow(page), `${width} ${theme}: contact overflow`);
        await page.getByRole('button', { name: 'Отправить в Telegram', exact: true }).click();
        assert.equal(await page.locator('#contact-name').evaluate(node => node === document.activeElement), true);
        assert.equal(await page.locator('#contact-name').getAttribute('aria-invalid'), 'true');
        await page.getByLabel('Имя', { exact: true }).fill('Тестовый участник');
        await page.getByLabel('Контакт', { exact: true }).fill('test@example.test');
        await page.getByLabel('Сообщение', { exact: true }).fill('Проверка формы обратной связи.');
        await page.getByRole('button', { name: 'Отправить в Telegram', exact: true }).click();
        await page.getByRole('alert').filter({ hasText: 'Сообщение не отправлено' }).waitFor();
        assert.equal(await page.locator('textarea').inputValue(), 'Проверка формы обратной связи.');
        await page.getByRole('button', { name: 'Отправить в Telegram', exact: true }).click();
        await page.getByRole('status').filter({ hasText: 'доставлено' }).waitFor();
        assert.equal(await page.locator('textarea').inputValue(), '');
        assert.ok(await noOverflow(page));
        if ([390, 1440].includes(width)) {
          await page.goto(`${fixture}?page=contact-admin&theme=${theme}`);
          await page.getByRole('heading', { name: 'Обратная связь', exact: true }).waitFor();
          await page.screenshot({ path: `${output}/contact-${theme}-${width}.png`, fullPage: true });
        }
        assert.deepEqual(errors, []);
        await page.close();
      }
      for (const width of [390, 1440]) {
        const page = await browser.newPage({ viewport: { width, height: 900 }, reducedMotion: 'reduce' });
        await page.goto(`${fixture}?page=contact-admin&theme=${theme}&scale=2`);
        await page.getByRole('heading', { name: 'Обратная связь', exact: true }).waitFor();
        assert.ok(await noOverflow(page), `${width} ${theme}: contact 200% overflow`);
        await page.close();
      }
      {
        const page = await browser.newPage({viewport:{width:390,height:900},reducedMotion:'no-preference'});
        await page.goto(`${fixture}?page=contact-admin&theme=${theme}&state=contact-sending`);
        await page.getByLabel('Имя',{exact:true}).fill('Проверка ожидания');
        await page.getByLabel('Контакт',{exact:true}).fill('test@example.test');
        await page.getByLabel('Сообщение',{exact:true}).fill('Локальная проверка состояния отправки.');
        await page.getByRole('button',{name:'Отправить в Telegram',exact:true}).click();
        assert.equal(await page.getByRole('button',{name:'Отправляем…'}).isDisabled(),true);
        assert.equal(await page.locator('textarea').isDisabled(),true);
        await page.getByRole('status').filter({hasText:'доставлено'}).waitFor();
        await page.close();
      }
      console.log(`${theme}: contact validation/retry/success, 320–1440px and 200% passed`);
    }
  } finally { await browser.close(); }
  execFileSync(process.execPath, [join(__dirname, 'check-first-visit-ui.cjs')], {
    stdio: 'inherit',
    env: { ...process.env, FIRST_VISIT_UI_URL: base, FIRST_VISIT_SCREENSHOTS: output,
      BROWSER_CHANNEL: process.env.BROWSER_CHANNEL || 'chrome' },
  });
})().catch(error => { console.error(error); process.exitCode = 1; });

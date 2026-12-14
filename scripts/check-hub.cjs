// Vite on loopback 5198, fresh tests/hub_browser_server.py on 5211. No live accounts.
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
(async () => {
  const b = await chromium.launch({
    channel: process.env.CHROME_CHANNEL,
    args: ['--enable-unsafe-swiftshader'],
  });
  const failures = [];
  let p;
  try {
    for (const [width, theme, language] of [
      [390, 'dark', 'ru'],
      [1440, 'light', 'en'],
      [320, 'light', 'en'],
      [900, 'dark', 'ru'],
      [899, 'light', 'ru'],
      [1920, 'dark', 'en'],
      [391, 'light', 'ru'],
    ]) {
      const mobile = width < 900;
      p = await b.newPage({ viewport: { width, height: mobile ? 840 : 920 } });
      p.setDefaultTimeout(5800);
      p.on('pageerror', (err) => failures.push(err.message));
      await p.addInitScript(
        ([theme, language]) => {
          localStorage.setItem('turbotears-theme', theme);
          localStorage.setItem('turbotears-language', language);
          localStorage.setItem('f1hub_stats', 'v1-no');
        },
        [theme, language],
      );
      const avatar = { helmet: 'scarlet', suit: 'scarlet', background: 'garage' };
      const person = {
        id: 1,
        user_id: 1,
        role: 'admin',
        display_name: 'Alex',
        avatar,
        style: { frame: 'classic', background: 'carbon', color: 'white' },
        profile_guide_seen: true,
        season: 2026,
        seasons: [2026],
        is_owner: true,
        records: [],
        predictions: [],
        scored_rounds: 0,
        total_points: 0,
      };
      const drivers = [
        { code: 'NOR', name: 'Lando Norris', constructorName: 'McLaren' },
        { code: 'LEC', name: 'Charles Leclerc', constructorName: 'Ferrari' },
      ];
      const round = { season: 2026, round: 4, event_name: 'Hungarian Grand Prix', short_code: 'HUN' };
      const data = {
        '/auth/me': person,
        '/admin/me': person,
        '/account/language': { language },
        '/profiles/me': person,
        '/profiles/me/trophies': { user_id: 1, pending: [], families: [], earned: [] },
        '/account/companion': { notification_channel: 'inbox', reminder_sessions: 0, notification_topics: 0 },
        '/drivers': { drivers },
        '/predictions/current': {
          ...round,
          status: 'ok',
          is_open: true,
          profile: { completed: true },
          drivers,
          opens_at_utc: new Date(Date.now() - 10000),
          deadline_utc: new Date(Date.now() + 3600000),
          server_now_utc: new Date(),
        },
        '/predictions/leaderboard': {
          season: 2026,
          entries: [
            {
              ...person,
              place: 1,
              podiums: 1,
              wins: 1,
              total_points: 29,
              average_points: 29,
              rounds_scored: 1,
              history: [{ ...round, points: 29, stage_place: 1, coins: 26 }],
            },
          ],
          rounds: [round],
          current_user_id: 1,
        },
      };
      await p.route('**/*', async (r) => {
        const url = new URL(r.request().url());
        if (url.hostname !== '127.0.0.1') return r.abort();
        if (url.pathname.startsWith('/api/hub/')) {
          const res = await r.fetch({ url: 'http://127.0.0.1:5211' + url.pathname + url.search });
          if (res.status() >= 400) failures.push(url.pathname + ' ' + res.status());
          return r.fulfill({ response: res });
        }
        if (url.pathname.startsWith('/api/profiles/avatar'))
          return r.fulfill({ response: await r.fetch({ url: 'http://127.0.0.1:5211/avatar' }) });
        if (url.pathname.startsWith('/api/'))
          return r.fulfill({
            json: data[url.pathname.slice(4)] || {},
            status: data[url.pathname.slice(4)] ? 200 : 404,
          });
        return r.continue();
      });
      const go = async (path) => {
        await p.goto('http://127.0.0.1:5198' + path);
        if (width === 391) await p.addStyleTag({ content: 'html{font-size:200%!important}' });
        await p.waitForTimeout(750);
      };
      const check = async (k) => {
        assert.equal(await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth), 0, k);
        console.log(width, k, 'ok');
      };
      await go('/profile');
      if (width === 390) {
        const next = () => p.locator('.first-visit-primary').click();
        await next();
        await p.locator('.tt-fan input').last().fill('AlexTT');
        await check('intro');
        await next();
        await p.locator('.tt-fan select').first().selectOption('LEC');
        await p.locator('.tt-fan select').nth(2).selectOption('Ferrari');
        await check('fan');
        await next();
        await p.locator('[data-step="4"]').waitFor();
        await next();
        await p.waitForTimeout(700);
        await go('/profile');
      }
      await p.locator('.tt-token').first().waitFor();
      await p.locator('.tt-panel button[aria-expanded]').first().click();
      await p.locator('.tt-item').first().waitFor();
      await check('catalog');
      const shelf = p.locator('.tt-shelf');
      const defects = await shelf.locator('.tt-item').evaluateAll((cards) =>
        cards
          .filter((card) => {
            const title = card.querySelector('strong'),
              meta = card.querySelector('small'),
              price = card.querySelector('.tt-price');
            const rect = (node) => node.getBoundingClientRect();
            return (
              card.scrollWidth > card.clientWidth + 1 ||
              rect(title).bottom > rect(meta).top + 1 ||
              rect(meta).bottom > rect(price).top + 1 ||
              rect(title).width < Math.min(82, card.clientWidth * 0.44)
            );
          })
          .map((card) => card.innerText),
      );
      assert.deepEqual(defects, []);
      if (process.env.TT_SHOTS) {
        await shelf.scrollIntoViewIfNeeded();
        await shelf.evaluate((el) => el.scrollIntoView({ block: 'start' }));
        await p.waitForTimeout(300);
        await p.screenshot({ path: process.env.TT_SHOTS + '/' + width + '.png' });
      }
      await p.locator('.tt-item').first().click();
      await p.locator('.tt-preview').scrollIntoViewIfNeeded();
      assert.equal(await p.locator('html').getAttribute('data-team'), 'ferrari');
      await check('shop');
      if (width === 390) {
        await p.locator('.tt-panel button.tt-primary').first().click();
        await p.locator('.tt-preview').waitFor({ state: 'detached' });
        await p.locator('.tt-item').first().click();
        await p.locator('.tt-panel button.tt-primary').first().click();
        await p.locator('.tt-preview').waitFor({ state: 'detached' });
        for (const kind of ['theme', 'livery', 'helmet', 'suit', 'highlight']) {
          await p.locator('.tt-shop-tabs button').first().click();
          await p.locator('.tt-shop-filters select').first().selectOption(kind);
          const product = p.locator('.tt-item').first();
          const itemId = await product.getAttribute('data-item');
          await product.click();
          await p.locator('.tt-shop button.tt-primary').click();
          const acquired = p.locator('.tt-item[data-item="' + itemId + '"]');
          await acquired.click();
          await p.locator('.tt-shop button.tt-primary').click();
          await acquired.waitFor();
          assert.match(await acquired.innerText(), /Надето/);
        }
        assert.equal(await p.locator('html').getAttribute('data-paint'), 'equipped');
        for (const part of ['suit', 'helmet'])
          assert.match(
            await p
              .locator('.profile-hero .avatar-portrait-' + part)
              .evaluate((el) => getComputedStyle(el).filter),
            /hue-rotate/,
          );
        await check('equipment');
      }
      await go('/contact-admin');
      await p.locator('.tt-panel .tt-primary').first().click();
      await p.locator('.tt-panel select').first().selectOption('bug');
      await p.locator('textarea').fill('Testing support');
      await check('ticket');
      if (width === 390) {
        await p.locator('.tt-panel button.tt-primary').click();
        await p.locator('.tt-message').waitFor();
      }
      await go('/predictions?tab=leaderboard');
      await p.locator('.forecast-name').click();
      await check('board');
      await go('/settings');
      await p.locator('.tt-fan').first().scrollIntoViewIfNeeded();
      await check('settings');
      await go('/admin?section=economy');
      await p.locator('.tt-panel input[name="place"]').first().waitFor();
      await check('admin');
      await p.close();
    }

    p = await b.newPage({ viewport: { width: 390, height: 844 } });
    await p.route('**/api/**', (r) => r.fulfill({ json: { tracks: true } }));

    await p.goto('http://127.0.0.1:5198/circuit-preview.html');
    await p.locator('.circuit-gallery-card').filter({ hasText: 'Hungarian' }).click();
    await p.locator('.circuit-map-launcher').click();
    await p.getByText('Открыть в 3D').click();

    await p.locator('canvas').waitFor();
    assert.ok(await p.locator('canvas').evaluate((canvas) => canvas.width <= canvas.clientWidth * 1.25 + 1));
    await p.locator('.tt-track').scrollIntoViewIfNeeded();
    await p.waitForTimeout(600);
    await p.getByText('На весь экран', { exact: false }).last().click();
    const box = await p.locator('.tt-expanded canvas').boundingBox();
    assert.ok(box && box.width > 300 && box.height > 200, JSON.stringify(box));
    await p.getByText('Детально', { exact: true }).click();
    await p.locator('.tt-track select').selectOption('lap');
    await p.waitForTimeout(300);
    await p.getByText('К схеме 2D').click();
    assert.equal(await p.locator('canvas').count(), 0);
    assert.deepEqual(failures, []);
    console.log('3D and resource teardown ok');
  } finally {
    await b.close();
  }
})();

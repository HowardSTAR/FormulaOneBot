// Local Vite server only. Network fixtures mirror an archived venue.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright'),
  assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch({
    channel: process.env.CHROME_CHANNEL,
    args: ['--enable-unsafe-swiftshader'],
  });
  try {
    const p = await browser.newPage({ viewport: { width: 375, height: 815 } });
    p.setDefaultTimeout(7500);
    const errors = [];
    p.on('pageerror', (err) => errors.push(err.message.slice(0, 130)));
    await p.addInitScript(() => {
      localStorage.setItem('f1hub_stats', 'v1-no');
      localStorage.setItem('turbotears-language', 'ru');
    });
    await p.route('**/api/**', (r) => {
      const path = new URL(r.request().url()).pathname;
      const race = {
        status: 'ok',
        season: 2027,
        round: 1,
        event_name: 'Bahrain Grand Prix',
        location: 'Sakhir',
        country: 'Bahrain',
        race_start_utc: new Date(Date.now() + 86400000).toISOString(),
      };
      if (path.endsWith('/seasons')) return r.fulfill({ json: { current: 2026, latest: 2027 } });
      if (path.endsWith('/season'))
        return r.fulfill({
          json: {
            season: 2027,
            races: [
              race,
              {
                ...race,
                round: 2,
                location: 'Portimão',
                country: 'Portugal',
                event_name: 'Portuguese Grand Prix',
              },
            ],
          },
        });
      return r.fulfill({
        json: path.endsWith('next-race')
          ? race
          : path.endsWith('features')
            ? { tracks: true }
            : path.includes('schedule')
              ? []
              : {},
      });
    });
    await p.goto('http://127.0.0.1:5198/');
    const route = p.locator('.home-spotlight-slide .home-circuit .track-route-border');
    await route.waitFor();
    assert.ok(await route.evaluate((path) => path.getAnimations().length > 0));
    assert.equal(await p.locator('.home-circuit canvas').count(), 0);
    await p.waitForFunction(() =>
      document.querySelector('.home-spotlight-slide .track-route-border.animation-complete'),
    );
    assert.equal(
      await p.evaluate(() =>
        performance.getEntriesByType('resource').some((r) => r.name.includes('trackScene')),
      ),
      false,
    );
    await p.locator('.home-spotlight-slide .home-circuit .circuit-map-launcher').click();
    await p.locator('dialog[open] canvas').waitFor();
    assert.match(await p.locator('dialog[open] .circuit-archive').textContent(), /2025.*2027/);
    await p.getByText('К схеме 2D').click();
    await p.locator('dialog[open] .circuit-2d').waitFor();
    await p.keyboard.press('Escape');
    await p.locator('dialog[open]').waitFor({ state: 'detached' });

    await p.goto('http://127.0.0.1:5198/season?year=2027&filter=all&round=1');
    const calendar = p.locator('.calendar-track .track-route-border');
    await calendar.waitFor();
    const previous = await calendar.getAttribute('d');
    await p.locator('button[aria-label*="Portuguese Grand Prix"][aria-pressed]').first().click();
    await p.waitForFunction(
      (old) => document.querySelector('.calendar-track .track-route-border')?.getAttribute('d') !== old,
      previous,
    );
    await calendar.waitFor();
    assert.ok(await calendar.evaluate((el) => el.getAnimations().length > 0));
    assert.equal(await p.locator('.calendar-track canvas').count(), 0);
    await p.locator('.calendar-track .circuit-map-launcher').click();
    await p.locator('dialog[open] canvas').waitFor();
    assert.equal(await p.locator('.tt-viewport span').count(), 16);
    await p.keyboard.press('Escape');
    await p.locator('dialog[open]').waitFor({ state: 'detached' });
    await p.goto('http://127.0.0.1:5198/circuit-preview.html');
    const cards = p.locator('.circuit-gallery-card');
    await cards.first().waitFor();
    const count = await cards.count();
    assert.equal(count, 27);
    for (let i = 0; i < count; i++) {
      const item = cards.nth(i),
        name = await item.locator('strong').innerText();
      await item.click();
      await p.locator('.circuit-map-launcher').click();
      const labels = await p.locator('dialog[open] svg text').count();
      await p.getByText('Открыть в 3D').click();
      await p.locator('canvas').waitFor();
      await p.waitForFunction(() => document.querySelector('.tt-viewport canvas')?.height > 150);
      const state = await p.evaluate(() => {
        const stage = document.querySelector('.tt-viewport'),
          c = stage.querySelector('canvas'),
          s = stage.querySelectorAll('span');
        return [s.length, s.length - stage.querySelectorAll('[hidden]').length, c.width, c.height];
      });
      console.log(name, labels, ...state);
      assert.equal(state[0], labels + 1, name);
      assert.equal(state[1], labels + 1, name);
      assert.ok(state[2] && state[3]);
      await p.keyboard.press('Escape');
      await p.locator('canvas').waitFor({ state: 'detached' });
    }
    assert.deepEqual(errors, []);
    console.log(count, 'ok');
  } finally {
    await browser.close();
  }
})();

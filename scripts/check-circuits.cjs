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
    await p.locator('.home-spotlight-slide .home-track-scene canvas').waitFor();
    await p.locator('.home-spotlight-slide .home-circuit .circuit-map-launcher').click();
    await p.locator('dialog[open] canvas').waitFor();
    assert.match(await p.locator('dialog[open] .circuit-archive').textContent(), /2025.*2027/);
    await p.getByText('К схеме 2D').click();
    await p.locator('dialog[open] .circuit-2d').waitFor();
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

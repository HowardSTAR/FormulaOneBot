import {test, expect, login, miniApp, telegramData, choose} from './fixtures.mjs';

test('01, 06, 29 · web account and linked Mini App share settings and favourites', async ({page, account}) => {
  const token = await login(page, account);
  const settings = {timezone:'Asia/Tokyo', notify_before:15, notifications_enabled:true, notify_before_minutes:[15,60]};
  const post = (headers = {}) => page.request.post('/api/account/settings', {headers, data:settings});
  expect((await post()).status()).toBe(403);
  expect((await post({'X-Telegram-Init-Data':telegramData(account.telegram, 3601)})).status()).toBe(401);
  await expect(await post({'X-CSRF-Token':token})).toBeOK();
  const code = await page.request.post('/__qa/link/'+account.telegram);
  await expect(code).toBeOK();
  await page.goto('/account');
  await page.locator('[name=telegram-code]').fill((await code.json()).code);
  await page.getByRole('button',{name:'Привязать', exact:true}).click();
  await expect(page.getByText('ID '+account.telegram,{exact:true})).toBeVisible();
  await page.context().clearCookies();
  await page.goto(miniApp('/settings',account.telegram));
  await expect(page.locator('html')).toHaveAttribute('data-telegram-mobile','true');
  const read = path => page.evaluate(async path => {
    const headers = {'X-Telegram-Init-Data':window.Telegram.WebApp.initData};
    return (await fetch(path,{headers})).json();
  },path);
  for (let i=0;i<2;i++) {
    await expect.poll(()=>read('/api/account/settings')).toMatchObject({timezone:'Asia/Tokyo', notify_before_minutes:[15,60]});
    expect(await read('/api/favorites')).toMatchObject({drivers:['NOR']});
    if (!i) await page.reload();
  }
  const csrf = await login(page, account);
  await expect(await page.request.post('/api/account/settings', {
    headers: {'X-CSRF-Token': csrf},
    data: {...settings, notification_channel: 'inbox', notify_before_minutes: [15]},
  })).toBeOK();
  await page.context().clearCookies();
  await expect.poll(() => read('/api/account/settings')).toMatchObject({
    notification_channel: 'inbox', notify_before_minutes: [15],
  });
});

test('02, 15 · guest draft follows first login only, logout revokes the old session', async ({page, account, request}) => {
  await page.goto('/predictions');
  await choose(page,'Победитель','NOR');
  await page.getByRole('button',{name:'Войти и сохранить черновик'}).click();
  await page.locator('input[name=email]').fill(account.email);
  await page.keyboard.press('Tab');
  await expect(page.locator('input[name=password]')).toBeFocused();
  await page.keyboard.type(account.password);
  await page.keyboard.press('Enter');
  await expect(page.getByRole('button',{name:'Победитель: Lando Norris'})).toBeVisible();
  const old = (await page.context().cookies()).find(c=>c.name==='turbotears_session');
  await page.goto('/account');
  await page.getByRole('button',{name:'Выйти из аккаунта'}).click();
  await expect(page.locator('input[name=email]')).toBeVisible();
  expect((await request.get('/api/auth/me',{headers:{cookie:old.name+'='+old.value}})).status()).toBe(401);
  const second = await (await request.post('/__qa/account')).json();
  await login(page,second);
  await page.goBack();
  const profile = page.locator('.prediction-profile-line strong');
  await expect(profile).toHaveText(second.name);
  await page.reload();
  await expect(profile).toHaveText(second.name);
  await expect(page.getByRole('button',{name:'Победитель: Выберите пилота'})).toBeVisible();
  await expect(page.getByText(/Черновик восстановлен/)).toHaveCount(0);
});

for (const width of [390,1440]) test('12, 15, 20 · login and forecast controls at '+width+'px', async ({page},info)=>{
  await page.setViewportSize({width,height:900});
  const capture=async (name)=>{
    await page.evaluate(()=>document.fonts.ready);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    const path=info.outputPath(name+'.png');
    await page.screenshot({path});
    await info.attach(name,{path,contentType:'image/png'});
  };
  await page.goto('/account');
  await page.locator('[name=email]').focus();
  await page.keyboard.press('Tab');
  await expect(page.locator('[name=password]')).toBeFocused();
  await capture('account');
  await page.goto('/predictions');
  const button=page.getByRole('button',{name:/^Победитель:/});
  await button.scrollIntoViewIfNeeded();
  await capture('predictions');
  await button.press('Enter');
  await expect(page.getByRole('dialog')).toBeVisible();
  await capture('picker');
  await page.keyboard.press('Escape');
  await expect(button).toBeFocused();
});

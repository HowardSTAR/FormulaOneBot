import {test, expect, login, miniApp, choose} from './fixtures.mjs';

test('03, 15, 18 · keyboard selection, connection loss, retry, double click and server readback', async ({page, account, request}) => {
  await login(page,account);
  await page.goto('/predictions?tab=form');
  const pole = page.getByRole('button',{name:/^Поул-позиция:/});
  await pole.focus();
  await page.keyboard.press('Enter');
  const search = page.getByRole('textbox',{name:'Поиск пилота'});
  await expect(search).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(pole).toBeFocused();
  await page.keyboard.press('Enter');
  await search.fill('NOR');
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  await expect(pole).toHaveAccessibleName('Поул-позиция: Lando Norris');
  for (const [label,code] of [['Победитель','NOR'],['2 место','PIA'],['3 место','VER'],['4 место','LEC'],
    ['5 место','HAM'],['Лучший круг','NOR'],['Первый сход','STR']]) await choose(page,label,code);
  await expect(page.locator('.prediction-safety-car').getByRole('button',{name:'Нет'})).toHaveAttribute('aria-pressed','true');
  const submit = page.getByRole('button',{name:'Отправить прогноз', exact:true});
  await page.route('**/api/predictions/current', route=>route.abort('internetdisconnected'),{times:1});
  await submit.press('Enter');
  await expect(page.locator('.predictions-page [role=alert]')).toBeVisible();
  await expect(pole).toHaveAccessibleName('Поул-позиция: Lando Norris');
  const writes = [];
  page.on('request', r=>{ if(r.method()==='POST' && r.url().endsWith('/api/predictions/current')) writes.push(r.postDataJSON()); });
  await submit.dblclick();
  await expect(page.getByRole('button',{name:'Обновить прогноз',exact:true})).toBeVisible();
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({round:4,season:expect.any(Number),safety_car:false});
  // Sign in independently, without reusing the first browser's cookies or local draft.
  await login({request}, account);
  const saved = await request.get('/api/predictions/current');
  await expect(saved).toBeOK();
  expect((await saved.json()).prediction).toMatchObject({winner_driver:'NOR', second_driver:'PIA', safety_car:false});
  await page.reload();
  await expect(pole).toHaveAccessibleName('Поул-позиция: Lando Norris');
});

test('16, 17 · Telegram launch routes, Back closes the picker before leaving the screen', async ({page, account, browserName})=>{
  await page.setViewportSize({width:390,height:820});
  const platform=browserName==='webkit'?'ios':'android';
  const open = tab=>page.goto(miniApp('/predictions?tab='+tab,account.telegram,platform));
  await open('leaderboard');
  await expect(page.locator('.prediction-leaderboard')).toBeVisible();
  await open('leagues');
  await expect(page.getByRole('textbox',{name:'Имя участника лиги'})).toBeVisible();
  await open('form');
  const name = page.locator('[name=predictionDisplayName]');
  await name.fill('Pilot TG');
  await page.getByRole('button',{name:'Сохранить имя',exact:true}).click();
  const trigger=page.getByRole('button',{name:/^Победитель:/});
  await trigger.click();
  const input = page.getByRole('textbox',{name:'Поиск пилота'});
  await input.fill('Stroll');
  await page.setViewportSize({width:390,height:355});
  await expect(input).toBeInViewport();
  await expect(page.locator('.driver-picker-option')).toBeInViewport();
  const back=()=>page.evaluate(()=>window.Telegram.WebView.receiveEvent('back_button_pressed'));
  await back();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(trigger).toBeVisible();
  await back();
  await expect.poll(()=>new URL(page.url()).pathname).toBe('/');
});

test('04 · a tab left open locks only the sprint and then the whole form', async ({page, account})=>{
  await login(page,account);
  const start = Date.UTC(2026,6,1,6);
  await page.clock.install({time:start-20000});
  await page.route('**/api/predictions/current',async route=>{
    const data=await (await route.fetch()).json();
    const now = await page.evaluate(()=>Date.now());
    const date=delta=>new Date(start+delta).toISOString();
    await route.fulfill({json:{...data,has_sprint:true,opens_at_utc:date(-3600000),sprint_deadline_utc:date(30000),
      deadline_utc:date(60000),server_now_utc:undefined,is_open:now<start+60000}});
  });
  await page.goto('/predictions');
  const sprint=page.getByRole('button',{name:/^Спринт-поул:/});
  const winner=page.getByRole('button',{name:/^Победитель:/});
  await expect(sprint).toBeEnabled();
  await page.clock.pauseAt(start+29000);
  await expect(sprint).toBeEnabled();
  await sprint.click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.clock.fastForward(1000);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(sprint).toBeDisabled();
  await expect(winner).toBeEnabled();
  await page.clock.fastForward(30000);
  await expect(winner).toBeDisabled();
});

test('20 · English names match the controls and persist across reloads', async ({page,account})=>{
  const token=await login(page,account);
  await expect(await page.request.post('/api/account/language',{headers:{'X-CSRF-Token':token},data:{language:'en'}})).toBeOK();
  await page.goto('/predictions');
  await expect(page.getByRole('button',{name:'Winner: Pick a driver'})).toBeVisible();
  await page.reload();
  await expect(page.getByRole('button',{name:'Winner: Pick a driver'})).toBeVisible();
});

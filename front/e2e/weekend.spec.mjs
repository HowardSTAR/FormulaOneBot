import {test, expect} from './fixtures.mjs';

const team='Aston Martin Aramco Formula One Team';
const results=['Andrea Kimi Antonelli','Oliver Bearman','Max Verstappen'].map((name,i)=>({
  name,driver:['ANT','BEA','VER'][i], team, position:i+1, points:[25,0,null][i],
  time:'1:30:20.123', gap:'+0.100', best:'1:30.123', status:i===2?'Retired':'Finished', laps:i===2?0:30,
}));
const races=[4,5].map(round=>({round,event_name:'Round '+round,available_practice_sessions:[1,2,3]}));

test('11 · cold start with slow, failed timing feed and retry',async ({page})=>{
  await page.setViewportSize({width:320,height:680});
  let release;
  const gate=new Promise(resolve=>{release=resolve;});
  await page.route('**/api/next-race', async route=>{await gate; await route.abort();},{times:1});
  await page.goto('/',{waitUntil:'domcontentloaded'});
  try {
    await expect(page.getByRole('region',{name:'Ближайшая гонка',exact:true})).toBeVisible();
    await page.getByRole('link',{name:'Меню',exact:true}).click();
    await expect(page.getByRole('heading',{name:'Меню'})).toBeVisible();
    await page.getByRole('button',{name:'Назад из меню'}).click();
  } finally {release();}
  await expect(page.getByRole('heading',{name:'Не удалось загрузить этап'})).toBeVisible();
  await page.getByRole('button',{name:'Повторить загрузку',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Сезон завершён'})).toBeVisible();
});

for (const theme of ['light','dark']) {
  test('12 · long names, zero and provisional points at six widths, '+theme, async ({page})=>{
    await page.addInitScript(theme=>localStorage.setItem('turbotears-theme',theme),theme);
    await page.route('**/api/season?*',r=>r.fulfill({json:{races}}));
    await page.route('**/api/sprint-results?*',r=>r.fulfill({json:{season:2025,round:4,results,data_incomplete:true}}));
    await page.goto('/sprint-results?season=2025&round=4');
    await expect(page.locator('html')).toHaveAttribute('data-theme',theme);
    const table=page.locator('.session-classification');
    const points=table.locator('tbody tr > td:last-child > span');
    await expect(points).toHaveText(['25','0','—']);
    await expect(page.getByText('Часть данных уточняется')).toBeVisible();
    await expect(table.locator('tbody tr:last-child > td:nth-last-child(2) > span')).toHaveText('0');
    await page.evaluate(()=>document.fonts.ready);
    for (const width of [320,390,768,899,900,1440]) {
      await page.setViewportSize({width,height:860});
      for (const scale of [100,200]) await test.step(width+'px × '+scale+'%',async ()=>{
        await page.evaluate(scale=>{document.documentElement.style.fontSize=scale+'%';},scale);
        await points.last().scrollIntoViewIfNeeded();
        await expect(points.last()).toBeInViewport();
        const layout=await table.evaluate(el=>{
          const rows=[...el.querySelectorAll('.session-result-row')].map(row=>row.getBoundingClientRect());
          const clipped=[...el.querySelectorAll('.session-result-identity, .session-result-identity small')]
            .filter(cell=>cell.scrollWidth>cell.clientWidth+1 || cell.scrollHeight>cell.clientHeight+1).map(cell=>cell.innerText);
          return {overflow:document.documentElement.scrollWidth-innerWidth, clipped,
            overlap:rows.slice(1).some((row,i)=>row.top+1<rows[i].bottom)};
        });
        expect(layout).toEqual({overflow:0,clipped:[],overlap:false});
      });
    }
  });
}

test('13 · archived practice deep link, reload, next round, Back and wrong source round',async ({page})=>{
  await page.route('**/api/season?*',r=>r.fulfill({json:{races}}));
  let mismatch=false;
  await page.route('**/api/practice-results?*',r=>{
    const params=new URL(r.request().url()).searchParams;
    return r.fulfill({json:{season:2025,round:mismatch?7:Number(params.get('round')),session:2,results}});
  });
  const title=page.locator('.weekend-session-title');
  const check=async round=>{
    await expect(title.locator('h1')).toHaveText('Практика 2');
    await expect(title.locator('p')).toContainText('Round '+round+' · 2025 · этап '+round);
    await expect(page.locator('.session-result-row')).toHaveCount(3);
  };
  await page.goto('/practice-results?season=2025&round=4&session=2');
  await check(4);
  await page.reload();
  await check(4);
  await page.locator('.protocol-options summary').click();
  await page.getByRole('combobox',{name:'Этап'}).click();
  await page.getByRole('option',{name:/Этап 5/}).click();
  await check(5);
  await page.goBack();
  await check(4);
  mismatch=true;
  await page.reload();
  await expect(page.locator('.weekend-empty')).toBeVisible();
  await expect(page.locator('.session-result-row')).toHaveCount(0);
});

for (const [timezoneId,times,days] of [
  ['America/New_York',['23:30','01:30','03:30'],['7','8','8']],
  ['Europe/Moscow',['07:30','09:30','10:30'],['8','8','8']],
]) test.describe(timezoneId,()=>{
  test.use({timezoneId});
  test('05, 14 · midnight, DST, ICS, changed time and cancellation',async ({page})=>{
    await page.goto('/next-race?season=2026&round=4');
    const timesOnPage=page.locator('.weekend-timetable time');
    await expect(timesOnPage).toHaveText(times);
    await expect(page.locator('.weekend-session-day strong')).toHaveText(days);
    const href=await page.locator('.calendar-download').getAttribute('href');
    const calendar=await page.request.get(href);
    await expect(calendar).toBeOK();
    const body=await calendar.text();
    for (const time of ['043000','063000','073000']) expect(body).toContain('DTSTART:20260308T'+time+'Z');
    let cancelled=false;
    await page.route('**/api/race-details?*',async r=>{
      const data=await (await r.fetch()).json();
      data.sessions[1].utc_iso='2026-03-08T06:45:00Z';
      await r.fulfill({json:{...data,is_cancelled:cancelled}});
    });
    await page.reload();
    await expect(timesOnPage.nth(1)).toHaveText(times[1].replace('30','45'));
    cancelled=true;
    await page.reload();
    await expect(page.getByText('Отменён организатором')).toBeVisible();
    await expect(page.locator('.calendar-download, .weekend-timetable')).toHaveCount(0);
  });
});

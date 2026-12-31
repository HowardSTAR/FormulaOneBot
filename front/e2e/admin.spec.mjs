import {test, expect, login} from './fixtures.mjs';

const path='/admin?section=recovery&season=2026&round=4';

test('10 · guest and regular account see no admin tools',async ({page,account})=>{
  for (const member of [false,true]) {
    if (member) await login(page,account);
    await page.goto(path);
    await expect(page.getByRole('heading',{name:'Доступ запрещён'})).toBeVisible();
    await expect(page.locator('.admin-control')).toHaveCount(0);
    const response=await page.request.get('/api/admin/tools/prediction-recovery/rounds?season=2026');
    expect([401,403]).toContain(response.status());
  }
});

test('09 · change round, discard confirmation, apply once and deduplicate result notice',async ({page,account})=>{
  await login(page,account);
  // All admin traffic stays in this UI fixture. Server-side receipts have separate pytest coverage.
  const rounds=[4,5].map(round=>({season:2026,round,event_name:'QA '+round,missing:['safety_car'],
    current:{},first_retirement_drivers:[]}));
  const checks=[],applied=[],sent=[];
  const recipients={telegram:1,web:2};
  await page.route('**/api/admin/**',route=>{
    const req=route.request(), url=new URL(req.url());
    const key=url.pathname.slice('/api/admin/'.length);
    const body=req.postDataJSON();
    const answer=json=>route.fulfill({json});
    if (key==='me') return answer({role:'admin',id:101});
    if (key==='tools/control') return answer({incomplete:[]});
    if (key==='tools/prediction-recovery/rounds') return answer({rounds});
    if (key==='tools/prediction-recovery') return answer(checks);
    if (key==='tools/prediction-recovery/preview') {
      const check={...body,id:'preview-'+checks.length,state:'ready',missing:[],changes:[],additions:{safety_car:1}};
      checks.push(check);
      return answer(check);
    }
    if (key.endsWith('/apply')) {applied.push([key,body.confirmation]);return answer({});}
    if (key==='tools/prediction-results/preview') {
      const round=Number(url.searchParams.get('round'));
      return answer({season:2026,round,body:'QA result '+round,fingerprint:'version-'+round,recipients,
        participants:1,already_sent:sent.includes('version-'+round)});
    }
    if (key==='tools/prediction-results/send') {
      sent.push(body.fingerprint);
      return answer({recipients,already_sent:false});
    }
    return route.fulfill({status:404,json:{}});
  });
  await page.goto(path);
  const check=page.getByRole('button',{name:/Проверить данные — без изменения баллов/});
  const result=page.locator('.recovery-result');
  const select=async round=>{
    await page.getByRole('combobox',{name:'Рассчитанный этап'}).click();
    await page.getByRole('option',{name:new RegExp('Этап '+round+' ')}).click();
  };
  await check.click();
  await expect(result.locator('h3')).toContainText('этап 4');
  await result.getByRole('textbox').fill('ПЕРЕСЧИТАТЬ');
  await select(5);
  await expect(result).toHaveCount(0);
  await select(4);
  await check.click();
  await expect(result.getByRole('textbox')).toHaveValue('');
  await result.getByRole('textbox').fill('ПЕРЕСЧИТАТЬ');
  await result.getByRole('button',{name:'Применить изменения очков'}).click();
  await expect(result.locator('.recovery-status')).toHaveText('Применено');
  expect(applied).toEqual([['tools/prediction-recovery/preview-1/apply','ПЕРЕСЧИТАТЬ']]);
  expect(sent).toHaveLength(0);
  await page.locator('summary').filter({hasText:'Рассылка итогов этапа'}).click();
  const notice=page.locator('.prediction-broadcast');
  await expect(notice.locator('pre')).toHaveText('QA result 4');
  await notice.getByRole('textbox').fill('ОТПРАВИТЬ');
  await notice.getByRole('button',{name:'Разослать итоги в Telegram и веб'}).click();
  await expect(notice.locator('.success')).toContainText('Рассылка создана');
  await notice.getByRole('button',{name:'Обновить предпросмотр рассылки'}).click();
  await expect(notice.getByText(/Эти итоги уже отправлены вручную/)).toBeVisible();
  await expect(notice.getByRole('textbox')).toHaveCount(0);
  expect(sent).toEqual(['version-4']);
});

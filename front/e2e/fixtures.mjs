import {test as base, expect} from '@playwright/test';
import {createHmac} from 'node:crypto';

export {expect};
export const test = base.extend({
  account: async ({request}, use) => {
    const response = await request.post('/__qa/account');
    await expect(response).toBeOK();
    await use(await response.json());
  },
  page: async ({page}, use) => {
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('response', r => {
      if (r.status() >= 500) errors.push(`${r.status()} ${new URL(r.url()).pathname}`);
    });
    await page.context().addInitScript(() => {
      localStorage.setItem('turbotears-onboarding-v2', JSON.stringify({status:'completed'}));
    });
    await use(page);
    expect(errors).toEqual([]);
  },
});

export async function login(page, account) {
  const response = await page.request.post('/api/auth/login', {data: {email:account.email, password:account.password}});
  await expect(response).toBeOK();
  return (await response.json()).csrf_token;
}

export function telegramData(id, age = 0) {
  const auth_date = String(Math.floor(Date.now()/1000) - age);
  const user = JSON.stringify({id, first_name:'QA'});
  const secret = createHmac('sha256','WebAppData').update('123456:TEST').digest();
  const hash = createHmac('sha256', secret).update(`auth_date=${auth_date}\nuser=${user}`).digest('hex');
  return new URLSearchParams({auth_date,user,hash}).toString();
}

// Boot the bundled Telegram SDK with the same launch parameters as a WebView.
export function miniApp(path, id, platform = 'ios') {
  return path + '#' + new URLSearchParams({tgWebAppData:telegramData(id),tgWebAppVersion:'8.0',tgWebAppPlatform:platform});
}

export async function choose(page, label, code) {
  const trigger = page.getByRole('button', {name:new RegExp('^'+label+':')});
  await trigger.click();
  const dialog = page.getByRole('dialog',{name:'Выберите пилота'});
  await dialog.getByRole('textbox').fill(code);
  await dialog.locator('.driver-picker-option:enabled').filter({has:page.getByText(code,{exact:true})}).click();
  await expect(dialog).toHaveCount(0);
}

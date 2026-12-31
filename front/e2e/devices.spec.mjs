import {test, expect, login} from './fixtures.mjs';
import {writeFile} from 'node:fs/promises';

test('19 · grant, revoke, renew and disconnect a browser push subscription', async ({account,page})=>{
  await login(page,account);
  // Only the browser permission, PushManager and delivery service are simulated.
  await page.addInitScript(()=>{
    const notification={permission:'default',requestPermission:async ()=>notification.permission='granted'};
    Object.defineProperty(window,'Notification',{value:notification});
    Object.defineProperty(window,'PushManager',{value:class {}});
    let subscription=null;
    const registration={
      pushManager:{
        getSubscription:async ()=>subscription,
        subscribe:async options=>{
          subscription={
            endpoint:'https://push.example.test/device/qa',options,
            unsubscribe:async ()=>{subscription=null;return true;},
            toJSON:()=>({keys:{auth:'test-auth',p256dh:'test-key'}}),
          };
          return subscription;
        },
      },
    };
    Object.defineProperty(navigator,'serviceWorker',{value:{
      ready:Promise.resolve(registration),getRegistration:async ()=>registration,register:async ()=>registration,
    }});
  });
  let registered=false,stale=false;
  const changes=[];
  await page.route('**/api/web-notifications**',route=>{
    const url=new URL(route.request().url());
    if (url.pathname.endsWith('/status')) return route.fulfill({json:{subscribed:registered,needs_refresh:stale}});
    if (url.pathname.endsWith('/subscription')) {
      changes.push(route.request().method());
      registered=route.request().method()==='POST';
      stale=false;
      return route.fulfill({json:{status:'ok'}});
    }
    return route.fulfill({json:{items:[],unread:0,next_before:null,push:{enabled:true,public_key:'YWJj',channel:'web'}}});
  });
  await page.goto('/notifications');
  const status=page.locator('.notifications-push-status');
  const permission=value=>page.evaluate(value=>{
    Notification.permission=value;
    window.dispatchEvent(new Event('focus'));
  },value);
  const click=name=>page.getByRole('button',{name,exact:true}).click();
  await expect(status).toHaveText('Выключены');
  await click('Включить push');
  await expect(status).toHaveText('Включены на этом устройстве');
  await permission('denied');
  await expect(status).toHaveText('Заблокированы браузером');
  stale=true;
  await permission('granted');
  await expect(status).toHaveText('Подписка устарела');
  await click('Переподключить push');
  await expect(status).toHaveText('Включены на этом устройстве');
  await click('Отключить push');
  await expect(status).toHaveText('Выключены');
  expect(changes).toEqual(['POST','DELETE','POST','DELETE']);
});

test.describe('mobile',()=>{
  test.use({viewport:{width:390,height:844},isMobile:true,hasTouch:true});
  test('37 · no WebGL, password controls and the 2D track remain usable',async ({page})=>{
    await page.addInitScript(()=>{
      Object.defineProperty(window,'WebGL2RenderingContext',{value:undefined});
      const original=HTMLCanvasElement.prototype.getContext;
      HTMLCanvasElement.prototype.getContext=function(type,...args) {
        return type.startsWith('webgl') ? null : original.call(this,type,...args);
      };
    });
    await page.goto('/account');
    const password=page.locator('[name=password]');
    await password.fill('QA sample');
    await expect(page.locator('.password-racer')).toHaveAttribute('data-status','fallback');
    await page.getByRole('button',{name:/^Показать пароль:/}).click();
    await expect(password).toHaveAttribute('type','text');
    await expect(password).toBeFocused();
    await page.getByRole('button',{name:/^Скрыть пароль:/}).click();
    await expect(password).toHaveAttribute('type','password');
    await page.goto('/next-race?season=2026&round=4');
    await page.locator('.circuit-map-launcher').click();
    await expect(page.locator('dialog[open] .circuit-2d svg').first()).toBeVisible();
    await expect(page.getByRole('button',{name:'Открыть в 3D'})).toHaveCount(0);
  });

  test('37 · first and repeat load, interaction, layout shifts, requests and bytes',async ({page},info)=>{
    test.setTimeout(75000);
    await page.addInitScript(()=>{
      window.shifts=null;
      if (PerformanceObserver.supportedEntryTypes?.includes('layout-shift')) {
        window.shifts=0;
        let start=0,last=0,sum=0;
        new PerformanceObserver(list=>{
          for (const shift of list.getEntries()) if (!shift.hadRecentInput) {
            if (shift.startTime-last>=1000 || shift.startTime-start>=5000) { start=shift.startTime;sum=0; }
            last=shift.startTime;
            sum+=shift.value;
            window.shifts=Math.max(window.shifts,sum);
          }
        }).observe({type:'layout-shift',buffered:true});
      }
    });
    const report=[];
    for (const [path,selector] of [['/','#home-race-title:visible'],['/account','[name=password]'],
      ['/next-race?season=2026&round=4','.circuit-map-launcher']]) {
      for (const visit of ['first','repeat']) {
        await page.goto(path,{waitUntil:'domcontentloaded'});
        const target=page.locator(selector);
        await expect(target).toBeVisible();
        const contentMs=await page.evaluate(()=>Math.round(performance.now()));
        let mode='menu';
        if (path==='/') {
          await page.getByRole('link',{name:'Меню',exact:true}).click();
          await expect(page.locator('.menu-page h1')).toBeVisible();
        } else if (path==='/account') {
          await target.click();
          const racer=page.locator('.password-racer');
          await expect(racer).toHaveAttribute('data-status',/^(ready|fallback)$/,{timeout:15000});
          mode=await racer.getAttribute('data-status');
        } else {
          await target.click();
          await expect(page.locator('dialog[open] .circuit-2d svg').first()).toBeVisible();
          mode='2D';
          if (await page.evaluate(()=>!!window.WebGL2RenderingContext)) {
            await page.getByRole('button',{name:'Открыть в 3D'}).click();
            await expect(page.locator('.tt-viewport canvas,.tt-track [role=alert]').first()).toBeVisible({timeout:15000});
            mode=await page.locator('.tt-viewport canvas').count()?'3D':'fallback';
          }
        }
        const metrics=await page.evaluate(()=>{
          const resources=performance.getEntriesByType('resource');
          const counts=new Map();
          for (const r of resources) counts.set(r.name,(counts.get(r.name)??0)+1);
          return {elapsed:Math.round(performance.now()),cls:window.shifts,requests:resources.length,
            repeats:[...counts].filter(([,n])=>n>1).map(([url,n])=>[new URL(url).pathname,n]),
            bytes:[...resources,...performance.getEntriesByType('navigation')].reduce((n,r)=>n+(r.transferSize||0),0)};
        });
        const {elapsed,...rest}=metrics;
        report.push({path,visit,contentMs,interactionMs:elapsed-contentMs,mode,...rest});
      }
    }
    const path=info.outputPath('mobile-performance.json');
    await writeFile(path,JSON.stringify(report,null,2));
    await info.attach('mobile-performance.json',{path,contentType:'application/json'});
  });
});

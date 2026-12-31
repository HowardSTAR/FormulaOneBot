import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const report = new URL('../node_modules/playwright-core/lib/vite/htmlReport/', import.meta.url);
const endpoint = '/job/F1Hub-main/Playwright/index.html';

function sha256(bytes) {
  return 'sha256-' + createHash('sha256').update(bytes).digest('base64');
}

const script = sha256(readFileSync(new URL('report.js', report)));
const css = sha256(readFileSync(new URL('report.css', report)));
const screenshotStyle = sha256('body {}');

for (const config of ['vps/nginx.conf', 'jenkins/nginx-jenkins.conf']) {
  const nginx = readFileSync(new URL(`../../deploy/${config}`, import.meta.url), 'utf8');
  const location = nginx.split(`location = ${endpoint} {`)[1]?.split(/\n\s*}/)[0];

  test(`Jenkins serves the installed Playwright renderer only on its report page in ${config}`, () => {
    assert.ok(location?.includes(`${endpoint};`), 'Proxy only the exact report URI');
    const policy = location.match(/add_header Content-Security-Policy "([^"]+)" always;/)?.[1];
    assert.ok(policy);
    assert.ok(policy.includes(`script-src '${script}';`), 'Check Playwright report.js and update its CSP hash');
    assert.ok(policy.includes(`style-src '${css}' '${screenshotStyle}';`), 'Pin report.css and the WebKit screenshot style');
    assert.ok(policy.includes("media-src 'self'"));
    assert.equal(nginx.split('proxy_hide_header Content-Security-Policy;').length, 2);
  });

  test(`Jenkins retains CSP reporting and trusts the same renderer in ${config}`, () => {
    const header = 'add_header Content-Security-Policy-Report-Only $playwright_report_only always;';
    assert.ok(location.includes('proxy_hide_header Content-Security-Policy-Report-Only;'));
    assert.ok(location.includes(header));
    assert.equal(nginx.split(header).length, 2);
    const map = nginx.split('map $upstream_http_content_security_policy_report_only $playwright_report_only {')[1]?.split('\n}')[0];
    assert.ok(map?.includes('default $upstream_http_content_security_policy_report_only;'));
    assert.ok(map.includes(`"$pw_before'${script}' $pw_after";`));
    assert.ok(map.includes('script-src'));
  });
}

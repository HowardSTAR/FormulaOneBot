import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const report = new URL('../node_modules/playwright-core/lib/vite/htmlReport/', import.meta.url);
const endpoint = '/job/F1Hub-main/Playwright/index.html';

function pin(file) {
  const bytes = readFileSync(new URL(file, report));
  return 'sha256-' + createHash('sha256').update(bytes).digest('base64');
}

for (const config of ['vps/nginx.conf', 'jenkins/nginx-jenkins.conf']) {
  test(`Jenkins serves the installed Playwright renderer only on its report page in ${config}`, () => {
    const nginx = readFileSync(new URL(`../../deploy/${config}`, import.meta.url), 'utf8');
    const location = nginx.split(`location = ${endpoint} {`)[1]?.split('}')[0];
    assert.ok(location?.includes(`${endpoint};`), 'Proxy only the exact report URI');
    const policy = location.match(/add_header Content-Security-Policy "([^"]+)" always;/)?.[1];
    assert.ok(policy);
    assert.ok(policy.includes(`script-src '${pin('report.js')}';`), 'Check Playwright report.js and update its CSP hash');
    assert.ok(policy.includes(`style-src '${pin('report.css')}';`), 'Check Playwright report.css and update its CSP hash');
    assert.ok(policy.includes("media-src 'self'"));
    assert.equal(nginx.split('proxy_hide_header Content-Security-Policy;').length, 2);
  });
}

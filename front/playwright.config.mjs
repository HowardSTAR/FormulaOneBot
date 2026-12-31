import {defineConfig} from '@playwright/test';
import {existsSync} from 'node:fs';
import {resolve} from 'node:path';

const port = 4189;
const baseURL = `http://127.0.0.1:${port}`;
const jenkins = process.env.PLAYWRIGHT_JENKINS === '1';
const bin = process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python';
const python = process.env.QA_PYTHON || ['../.tmp/qa-venv', process.env.VIRTUAL_ENV, '../.venv']
  .filter(Boolean).map(dir => resolve(dir, bin)).find(file => existsSync(file)) || 'python';

export default defineConfig({
  testDir: './e2e',
  outputDir: jenkins ? '/tmp/results' : '../.tmp/playwright/results',
  reporter: [
    ['list'],
    ['html', {outputFolder: jenkins ? '/reports/playwright' : '../.tmp/playwright/report', open: 'never'}],
    ...(jenkins ? [['junit', {outputFile: '/reports/playwright.xml', includeProjectInTestName: true}]] : []),
  ],
  timeout: jenkins ? 90000 : 35000,
  expect: {timeout: jenkins ? 15000 : 6000},
  workers: jenkins ? 1 : 2,
  retries: 0,
  forbidOnly: true,
  use: {
    baseURL, locale: 'ru-RU', timezoneId: 'Europe/Moscow', reducedMotion: 'reduce',
    serviceWorkers: 'block', screenshot: 'only-on-failure', trace: 'retain-on-failure',
    video: jenkins ? {mode: 'on', size: {width: 800, height: 600}} : 'off',
    actionTimeout: jenkins ? 15000 : 6500,
  },
  projects: [
    {name: 'chromium', use: {browserName: 'chromium'}},
    {name: 'webkit', use: {browserName: 'webkit'}},
    {name: 'chrome', use: {browserName: 'chromium', channel: 'chrome'}},
  ].map(({name, use}) => ({name, use: {...use, extraHTTPHeaders: {'X-QA-Browser': name}}})),
  webServer: jenkins ? undefined : {
    command: `"${python}" ../scripts/qa_web.py ${port}`,
    url: baseURL + '/health', timeout: 120000, reuseExistingServer: false,
    gracefulShutdown: {signal: 'SIGTERM', timeout: 5000},
  },
});

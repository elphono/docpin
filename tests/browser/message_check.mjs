// A page's own script hands a text to its session, in a real headless Chromium.
//
//   node message_check.mjs <playwright-dir> <base-url> <doc-id> <out-dir> <file-name>
//
// The Python side (tests/test_browser.py) serves a neutral task board whose
// script listens for `docpin:ready` and, on a click of its own button, calls
// `window.docpin.send(...)`; an open session waits for the document. It checks
// afterwards that the waiting session got the text word for word.
import { createRequire } from 'node:module';
import { join } from 'node:path';

const [pwDir, base, docId, outDir, fileName] = process.argv.slice(2);
const require = createRequire(join(pwDir, 'package.json'));
const { chromium } = require('playwright');

const fail = (msg) => { console.error('FAIL ' + msg); process.exit(1); };
const step = (msg) => console.log('OK   ' + msg);

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 1000, height: 700 } });
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const outcome = async () => {
    await page.waitForFunction(() => document.getElementById('outcome').textContent !== '',
      null, { timeout: 10000 }).catch(() => fail('the page never heard back from docpin.send'));
    const text = await page.locator('#outcome').textContent();
    await page.evaluate(() => { document.getElementById('outcome').textContent = ''; });
    return text;
  };

  // 1. The overlay announces itself once, after window.docpin exists.
  await page.goto(`${base}/docs/${docId}`);
  await page.waitForFunction(() => window.__readyEvents === 1, null, { timeout: 5000 })
    .catch(() => fail('docpin:ready never reached the page'));
  const seen = await page.evaluate(() => [window.__docpinAtReady, typeof window.docpin.send]);
  if (seen.join() !== 'object,function') fail('at docpin:ready, window.docpin was ' + seen);
  await page.waitForTimeout(300);
  if (await page.evaluate(() => window.__readyEvents) !== 1) fail('docpin:ready came more than once');
  step('docpin:ready arrives once, window.docpin.send exists by then');

  // 2. A click on the page's own button: the waiting session gets the text.
  await page.locator('#task-3').check();
  await page.locator('#hand-over').click();
  const first = await outcome();
  if (!first.startsWith('OK The message delivered to the open session sess-browser')) {
    fail('the first send says: ' + first);
  }
  step('a click hands the text over, and the promise resolves with: ' + first.slice(3));

  // 3. A refusal is a rejected promise with the reason: an empty text...
  const empty = await page.evaluate(() => window.docpin.send('  ')
    .then(() => 'resolved', (err) => (err instanceof Error) + ' ' + err.message));
  if (!empty.startsWith('true the message is empty')) fail('an empty text gave: ' + empty);
  // ... and a session nobody can reach (no waiter left, the tab fails).
  await page.locator('#task-5').check();
  await page.locator('#hand-over').click();
  const second = await outcome();
  if (!second.startsWith('ERR ') || !second.includes('no terminal could be opened')) {
    fail('a send no session took says: ' + second);
  }
  step('a refused send rejects with its reason: ' + second.slice(4));

  // 4. The overlay is still there, untouched: its pill.
  if (!await page.locator('annotate-root .pill-open').count()) fail('the overlay pill is gone');
  await page.screenshot({ path: join(outDir, 'message.png') });

  // 5. The same page outside docpin (the raw file): no window.docpin.
  await page.goto(`${base}/docs/${docId}/files/${fileName}`);
  await page.waitForTimeout(300);
  const raw = await page.evaluate(() => [typeof window.docpin, window.__readyEvents]);
  if (raw.join() !== 'undefined,0') fail('outside docpin, the page saw ' + raw);
  step('outside docpin, the page has no window.docpin and no docpin:ready');

  if (errors.length) fail('page errors: ' + errors.join(' | '));
  step('no page error');
} finally {
  await browser.close();
}

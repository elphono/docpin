// Drives the index page in a real headless Chromium: every tray control, and
// attaching a document to a session through the picker, and by dragging it
// onto a session group.
//
//   node index_check.mjs <playwright-dir> <base-url> <out-dir> <folder-to-add>
//
// The Python side (tests/test_browser.py) prepares five documents in three
// groups (an open session, another session, no session), the conversations
// the picker offers, and a folder holding a sixth document; it checks what
// reached the registry, the disk, the tracked folders and the daemon.
// Screenshots of the full page are written to <out-dir>, light and dark, at
// desktop and phone width, before anything is changed.
import { createRequire } from 'node:module';
import { join } from 'node:path';

const [pwDir, base, outDir, folder] = process.argv.slice(2);
const require = createRequire(join(pwDir, 'package.json'));
const { chromium } = require('playwright');

const fail = (msg) => { console.error('FAIL ' + msg); process.exit(1); };
const step = (msg) => console.log('OK   ' + msg);

const browser = await chromium.launch();
try {
  const page = await browser.newPage({ viewport: { width: 1100, height: 900 } });
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const dialogs = [];
  page.on('dialog', async (d) => { dialogs.push(d.message()); await d.accept(); });
  await page.goto(base + '/');
  await page.waitForSelector('section .doc');
  await page.waitForFunction(() => document.querySelectorAll('.doc').length === 10);

  const heads = await page.locator('#groups .group h3').allTextContents();
  if (heads.length !== 5 || !heads.includes('Live session') || !heads.includes('Other session') ||
      !heads.includes('Gone session') || !heads.includes('session s-untitl') ||
      heads[4] !== 'documents without a known session') {
    fail('groups: ' + JSON.stringify(heads));
  }
  step('grouped by session, unknown last: ' + JSON.stringify(heads));
  const group = (title) => page.locator('#groups .group', { has: page.locator('h3', { hasText: title }) });
  // Sessions gathered by repository: Live session and the untitled one (run
  // in `repo/sub`) in the git repository `repo`, Other session in `other`, a
  // folder no repository holds; the documents without a session after both,
  // in no repository section. Registered within the same second, the groups
  // may come in either order: the comparison is sorted.
  const repos = (await page.locator('#groups > .repo').evaluateAll((nodes) => nodes.map((n) => [
    n.querySelector('h2').textContent, n.querySelector('.repo-kicker').textContent,
    [...n.querySelectorAll('.group h3')].map((h) => h.textContent).sort()]))).sort();
  if (JSON.stringify(repos) !== JSON.stringify([['gone', 'Folder', ['Gone session']],
    ['other', 'Folder', ['Other session']],
    ['repo', 'Repository', ['Live session', 'session s-untitl']]])) {
    fail('repository sections: ' + JSON.stringify(repos));
  }
  const chips = async (title) => group(title).locator('.chip').allTextContents();
  if (!(await chips('session s-untitl')).includes('sub') ||
      (await chips('Live session')).some((text) => text.includes('repo'))) {
    fail('folder chips: ' + JSON.stringify([await chips('session s-untitl'), await chips('Live session')]));
  }
  const last = await page.locator('#groups > *').last().evaluate((n) => n.matches('.group.unknown'));
  if (!last) fail('the documents without a session are not last, outside the repositories');
  step('sessions gathered by repository: ' + JSON.stringify(repos));
  const row = (title) => page.locator('.doc', { hasText: title });
  const kicker = async (title) => (await group(title).locator('.group-kicker').textContent()).trim();
  if (await kicker('Live session') !== 'Open session' ||
      !(await group('Live session').evaluate((node) => node.classList.contains('open')))) {
    fail('Live session not marked open');
  }
  if (await kicker('Other session') !== 'Session' ||
      await group('Other session').evaluate((node) => node.classList.contains('open'))) {
    fail('Other session shown open');
  }
  step('the open session is marked open, the other one is not');
  if (!(await row('Alpha').locator('.badge.live').count())) fail('no listening badge on Alpha');
  const classes = {};
  for (const title of ['Alpha', 'Charlie', 'Echo', 'Foxtrot']) classes[title] = await row(title).getAttribute('class');
  if (!classes.Alpha.includes('pending') || !classes.Echo.includes('delivered') ||
      !classes.Foxtrot.includes('missing') || classes.Charlie !== 'doc') fail('row states: ' + JSON.stringify(classes));
  if ((await row('Alpha').locator('.badge.accent').textContent()) !== '1 note to send') fail('pending badge');
  if (!(await row('Foxtrot').locator('.badge.danger').count())) fail('no missing-file badge');
  step('states at a glance: ' + JSON.stringify(classes));
  const stats = await page.locator('#overview .value').allTextContents();
  if (JSON.stringify(stats) !== '["10","2","1"]') fail('overview: ' + JSON.stringify(stats));
  step('overview: documents, notes to send, sessions open = ' + stats.join(', '));
  if ((await row('Alpha').getByRole('button', { name: 'Send to session' }).getAttribute('class')) !== 'primary' ||
      (await row('Charlie').getByRole('button', { name: 'Send to session' }).getAttribute('class')) === 'primary') {
    fail('Send to session is the main action only where notes wait');
  }
  step('the main action stands out only where notes wait');

  // Screenshots with every kind of row, before anything changes.
  const fits = async (width) => {
    const wide = await page.evaluate(() => document.documentElement.scrollWidth);
    if (wide > width) fail('horizontal scroll at ' + width + ' px: ' + wide);
  };
  await page.screenshot({ path: join(outDir, 'index-light.png'), fullPage: true });
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.screenshot({ path: join(outDir, 'index-dark.png'), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await fits(390);
  await page.screenshot({ path: join(outDir, 'index-phone-dark.png'), fullPage: true });
  await page.emulateMedia({ colorScheme: 'light' });
  await page.screenshot({ path: join(outDir, 'index-phone.png'), fullPage: true });
  await page.setViewportSize({ width: 1100, height: 900 });
  step('screenshots taken; fits at 390 px');

  // The id chip (2026-11-18): an open session's is a plain chip, never a
  // button (it gets no second tab); a closed session's resumes THAT session
  // in a terminal tab, and the click does not fold its group.
  const idChip = (title) => group(title).locator('.group-meta .chip.mono', { hasText: /^s-/ });
  const liveChip = await idChip('Live session').evaluate((n) => [n.tagName, n.textContent, n.title]);
  if (liveChip[0] !== 'SPAN' || liveChip[1] !== 's-live' || !liveChip[2].includes('already open in a terminal') ||
      await group('Live session').locator('.group-meta button').count()) {
    fail('the open session\'s id chip: ' + JSON.stringify(liveChip));
  }
  const otherChip = idChip('Other session');
  const otherInfo = await otherChip.evaluate((n) => [n.tagName, n.textContent, n.title, n.className]);
  if (otherInfo[0] !== 'BUTTON' || otherInfo[1] !== 's-other' || !otherInfo[2].includes('s-other') ||
      !otherInfo[2].startsWith('Resume this session in a terminal tab') || !otherInfo[3].includes('chip')) {
    fail('the closed session\'s id chip: ' + JSON.stringify(otherInfo));
  }
  await group('Other session').locator('.group-head').screenshot({ path: join(outDir, 'index-resume-chip.png') });
  await otherChip.click();
  await page.waitForFunction(() => document.getElementById('message').textContent.includes('resumed in a terminal tab'));
  const resumed = await page.locator('#message').textContent();
  if (!resumed.startsWith('Other session resumed in a terminal tab, in ') || !resumed.endsWith('/other.')) {
    fail('resume message: ' + resumed);
  }
  if (await group('Other session').evaluate((n) => n.classList.contains('folded'))) fail('the id chip folded its group');
  step('the open session\'s id is a plain chip; the other one resumes it: ' + resumed);

  // The filter and the "Notes to send" view.
  await page.locator('#filter').fill('echo');
  await page.waitForFunction(() => document.querySelectorAll('.doc').length === 1);
  await page.locator('#filter').fill('');
  await page.locator('#show-pending').click();
  await page.waitForFunction(() => document.querySelectorAll('.doc').length === 2 &&
    [...document.querySelectorAll('.doc')].every((n) => /Alpha|Kilo/.test(n.textContent)));
  await page.locator('#show-all').click();
  await page.waitForFunction(() => document.querySelectorAll('.doc').length === 10);
  step('filter by text, and "Notes to send" shows Alpha and Kilo');

  // Attach Bravo, which has no known session, through the picker.
  await row('Bravo').getByRole('button', { name: 'Attach to session…' }).click();
  await page.waitForSelector('#picker[open] .option');
  const options = page.locator('#picker .option');
  const names = await options.locator('.name').allTextContents();
  if (JSON.stringify(names) !== '["Live session","Other session","Untitled session","Gone session"]') {
    fail('picker: open first, then most recent, never a subagent nor an unresumable one: ' + JSON.stringify(names));
  }
  if (!(await options.nth(0).locator('.badge.live').count())) fail('no open badge in the picker');
  step('picker lists ' + JSON.stringify(names));
  if (await page.evaluate(() => document.activeElement.id) !== 'picker-search') fail('the search field has no focus');
  if (await page.locator('#picker-detach').isVisible()) fail('Detach offered for a document without a session');
  await page.screenshot({ path: join(outDir, 'index-picker.png') });
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.screenshot({ path: join(outDir, 'index-picker-dark.png') });
  await page.emulateMedia({ colorScheme: 'light' });
  await page.setViewportSize({ width: 390, height: 844 });
  await fits(390);
  await page.screenshot({ path: join(outDir, 'index-picker-phone.png') });
  await page.setViewportSize({ width: 1100, height: 900 });
  const typed = async (text, want) => {
    await page.locator('#picker-search').fill(text);
    const got = await options.locator('.name').allTextContents();
    if (JSON.stringify(got) !== JSON.stringify(want)) fail('typing ' + text + ': ' + JSON.stringify(got));
  };
  await typed('third', ['Untitled session']);          // its folder
  await typed('s-unt', ['Untitled session']);          // the start of its id
  await typed('untitled-zzz', []);
  await typed('other', ['Other session']);             // its title
  step('the picker filters on folder, start of id and title');
  await page.locator('#picker-search').press('Enter');
  await page.waitForFunction(() => !document.getElementById('picker').open);
  await page.waitForFunction(() => [...document.querySelectorAll('#groups .group')].some((s) =>
    s.querySelector('h3').textContent === 'Other session' && s.textContent.includes('Bravo')));
  const attached = await page.locator('#message').textContent();
  if (!attached.startsWith('Bravo attached to Other session')) fail('attach message: ' + attached);
  step('Enter attached Bravo, which moved to Other session: ' + attached);

  // From the More menu: the current session is marked; Esc closes the picker.
  await row('Charlie').locator('summary.more-toggle').click();
  await row('Charlie').getByRole('button', { name: 'Attach to session…' }).click();
  await page.waitForSelector('#picker[open] .option');
  const current = await page.locator('#picker .option', { has: page.locator('.badge', { hasText: 'current' }) })
    .locator('.name').allTextContents();
  if (JSON.stringify(current) !== '["Live session"]') fail('current session: ' + JSON.stringify(current));
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.getElementById('picker').open);
  if (await group('Live session').locator('.doc', { hasText: 'Charlie' }).count() !== 1) fail('Esc changed something');
  step('the picker marks the current session, Esc closes it and changes nothing');

  await row('Charlie').locator('summary.more-toggle').click();
  await row('Charlie').getByRole('button', { name: 'Attach to session…' }).click();
  await page.waitForSelector('#picker[open] .option');
  await page.locator('#picker-detach').click();
  await page.waitForFunction(() => !document.getElementById('picker').open);
  await page.waitForFunction(() => [...document.querySelectorAll('#groups .group')].some((s) =>
    s.querySelector('h3').textContent === 'documents without a known session' && s.textContent.includes('Charlie')));
  step('Detach from the picker: ' + (await page.locator('#message').textContent()));

  await row('Bravo').locator('summary.more-toggle').click();
  await row('Bravo').getByRole('button', { name: 'Detach' }).click();
  await page.waitForFunction(() => [...document.querySelectorAll('#groups .group')].some((s) =>
    s.querySelector('h3').textContent === 'documents without a known session' && s.textContent.includes('Bravo')));
  step('Detach: ' + (await page.locator('#message').textContent()));

  await row('Alpha').getByRole('button', { name: 'Send to session' }).click();
  await page.waitForFunction(() => document.getElementById('message').textContent.includes('delivered to the open session'));
  if (!(await page.locator('#toast.show').count())) fail('the answer of an action is not shown');
  step('send: ' + (await page.locator('#message').textContent()));

  await row('Bravo').locator('summary.more-toggle').click();
  await row('Bravo').getByRole('button', { name: 'Unmanage' }).click();
  await page.waitForFunction(() => !document.getElementById('groups').textContent.includes('Bravo'));
  step('unmanage: row gone after confirm');

  await row('Charlie').locator('summary.more-toggle').click();
  await row('Charlie').getByRole('button', { name: 'Delete file…' }).click();
  await page.waitForFunction(() => !document.getElementById('groups').textContent.includes('Charlie'));
  step('delete: row gone after confirm');

  const tracked = await page.locator('#folder-list .tracked').allTextContents();
  if (tracked.length !== 1 || !tracked[0].includes('only under a docs/ folder')) {
    fail('default folder: ' + JSON.stringify(tracked));
  }
  step('default folder shown: ' + tracked[0]);
  const parent = folder.slice(0, folder.lastIndexOf('/') + 1);
  await page.locator('#folder-input').fill(parent);
  await page.waitForFunction((want) => [...document.querySelectorAll('#folder-suggest option')]
    .some((o) => o.value === want), folder + '/');
  step('subfolders proposed while typing');
  await page.locator('#folder-input').fill(folder);
  await page.getByRole('button', { name: 'Add folder' }).click();
  await page.waitForFunction(() => document.getElementById('message').textContent.startsWith('Tracked:'));
  await page.waitForFunction(() => document.getElementById('scan-state').textContent.includes('1 document(s) added'));
  await page.waitForFunction(() => document.getElementById('groups').textContent.includes('Delta'));
  step('folder added, its recent document listed: ' + (await page.locator('#scan-state').textContent()));
  await page.screenshot({ path: join(outDir, 'index-folders.png'), fullPage: true });

  await page.locator('.tracked', { hasText: 'every .html' }).getByRole('button', { name: 'Remove' }).click();
  await page.waitForFunction(() => document.querySelectorAll('#folder-list .tracked').length === 1);
  step('folder removed after confirm');

  // Excluded folders (2026-10-19): Delta's folder, no longer tracked, still
  // holds a listed document; excluding it unmanages that document.
  if (await page.locator('#excluded-list .tracked').count()) fail('an excluded folder before any');
  await page.locator('#exclude-input').fill(parent);
  await page.waitForFunction((want) => [...document.querySelectorAll('#folder-suggest option')]
    .some((o) => o.value === want), folder + '/');
  step('the folder to exclude is offered the same subfolders');
  await page.locator('#exclude-input').fill(folder);
  await page.getByRole('button', { name: 'Exclude', exact: true }).click();
  await page.waitForFunction(() => document.getElementById('message').textContent.startsWith('Excluded:'));
  const excluded = await page.locator('#message').textContent();
  if (!excluded.includes('1 document(s) under it unmanaged')) fail('exclusion: ' + excluded);
  await page.waitForFunction(() => !document.getElementById('groups').textContent.includes('Delta'));
  const excludedRows = await page.locator('#excluded-list .tracked').allTextContents();
  if (excludedRows.length !== 1 || !excludedRows[0].includes('nothing under it is a document')) {
    fail('excluded list: ' + JSON.stringify(excludedRows));
  }
  await page.locator('#folders').screenshot({ path: join(outDir, 'index-excluded.png') });
  step('folder excluded after confirm, its listed document unmanaged: ' + excluded);
  await page.locator('#excluded-list .tracked').getByRole('button', { name: 'Remove' }).click();
  await page.waitForFunction(() => !document.querySelectorAll('#excluded-list .tracked').length &&
    document.getElementById('message').textContent.startsWith('No longer excluded'));
  step('exclusion removed: ' + (await page.locator('#message').textContent()));

  // Cleanup files in every group (2026-10-20), and in a session's group it
  // takes the documents of THAT session only: Foxtrot, in the untitled
  // session, whose file is missing (never protected), goes; nothing of
  // another group moves, though Juliet and Golf could be taken.
  const groupCount = await page.locator('#groups .group').count();
  const buttons = await page.locator('#groups .group > .group-head .group-tools .cleanup').count();
  if (groupCount !== 5 || buttons !== groupCount) fail('Cleanup files per group: ' + buttons + '/' + groupCount);
  const idsBefore = await page.evaluate(() => [...document.querySelectorAll('#groups .doc')].map((n) => n.dataset.id));
  const foxtrotId = await row('Foxtrot').getAttribute('data-id');
  await group('Other session').screenshot({ path: join(outDir, 'index-session-group.png') });
  const untitled = group('session s-untitl');
  await untitled.getByRole('button', { name: 'Cleanup files' }).click();
  await page.waitForSelector('#cleanup[open]');
  const sessionDialog = await page.evaluate(() => ['cleanup-title', 'cleanup-text', 'cleanup-kept', 'cleanup-confirm']
    .map((id) => document.getElementById(id).textContent));
  const sessionItems = await page.locator('#cleanup-list li').allTextContents();
  if (sessionDialog[0] !== 'Clean up the documents of session s-untitl' ||
      sessionDialog[1] !== '1 document leaves the list now, with its notes. 1 file is already missing: ' +
        'nothing to delete there.' || sessionDialog[2] !== '' ||
      sessionDialog[3] !== 'Unmanage 1 document' || sessionItems.length !== 1 ||
      !sessionItems[0].startsWith('Foxtrot ') || !sessionItems[0].endsWith('file missing')) {
    fail('session cleanup confirmation: ' + JSON.stringify([sessionDialog, sessionItems]));
  }
  step('a session group asks first: ' + sessionDialog[0] + ' | ' + sessionItems[0]);
  await page.evaluate(() => document.getElementById('toast').classList.remove('show'));
  await page.screenshot({ path: join(outDir, 'index-cleanup-session.png') });
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.screenshot({ path: join(outDir, 'index-cleanup-session-dark.png') });
  await page.setViewportSize({ width: 375, height: 812 });
  await fits(375);
  await page.screenshot({ path: join(outDir, 'index-cleanup-session-phone.png') });
  await page.emulateMedia({ colorScheme: 'light' });
  await page.setViewportSize({ width: 1100, height: 900 });
  await page.locator('#cleanup-confirm').click();
  await page.waitForFunction(() => !document.getElementById('cleanup').open &&
    document.getElementById('message').textContent === '1 document(s) of the session s-untitl unmanaged; ' +
      '1 had no file any more.');
  await page.waitForFunction((gone) => !document.querySelector('#groups .doc[data-id="' + gone + '"]'), foxtrotId);
  const idsAfter = await page.evaluate(() => [...document.querySelectorAll('#groups .doc')].map((n) => n.dataset.id));
  const expected = idsBefore.filter((id) => id !== foxtrotId).sort();
  if (JSON.stringify(idsAfter.sort()) !== JSON.stringify(expected)) {
    fail('a session cleanup touched another group: ' + JSON.stringify([idsBefore, idsAfter]));
  }
  step('session cleanup: ' + (await page.locator('#message').textContent()) + '; every other document stays');

  await page.locator('#days').selectOption('30');
  await page.getByRole('button', { name: 'Rescan all folders' }).click();
  await page.waitForFunction(() => document.getElementById('message').textContent.startsWith('Rescan started'));
  // A rescan also clears (2026-10-19): Juliet, 40 days old, leaves the list;
  // Echo, as old, is delivered (the session is on it): protected.
  await page.waitForFunction(() => document.getElementById('scan-state').textContent
    .includes('0 document(s) added, 1 older one(s) removed (1 kept'));
  await page.waitForFunction(() => !document.getElementById('groups').textContent.includes('Juliet'));
  if (await page.locator('.doc', { hasText: 'Bravo' }).count()) fail('the rescan brought back an unmanaged document');
  if (!(await page.locator('.doc', { hasText: 'Echo' }).count())) fail('the rescan took a protected document');
  step('rescan: ' + (await page.locator('#scan-state').textContent()));

  // Folding (2026-10-19): a session group (its chevron) and the folder
  // section that holds it (its header) fold, keep their count, and stay
  // folded across a redraw and a reload; unfolded, nothing is left in the
  // storage. The group folds first: once its section is folded, it is hidden.
  const other = group('Other session');
  const repoBox = page.locator('#groups > .repo', { has: page.locator('h2', { hasText: /^other$/ }) });
  const isFolded = (loc) => loc.evaluate((n) => n.classList.contains('folded'));
  const counts = async () => (await other.locator('.group-meta .chip', { hasText: 'document' }).textContent()).trim()
    + ' | ' + (await repoBox.locator('.repo-facts').textContent()).trim();
  const open = await counts();
  if (!open.startsWith('1 document | ') || !/^1 document \| \d+ sessions? · \d+ documents?$/.test(open)) {
    fail('counts before folding: ' + open);
  }
  const foldedState = async () => {
    if (!(await isFolded(other)) || !(await isFolded(repoBox))) fail('not folded any more');
    if (await other.locator('.doc').first().isVisible()) fail('a folded group still shows its documents');
    if (await repoBox.locator('.repo-sessions').isVisible()) fail('a folded repository still shows its sessions');
    const shown = await counts();
    if (shown !== open) fail('folded counts: ' + shown + ', open: ' + open);
    if (await other.locator('.fold-toggle').getAttribute('aria-expanded') !== 'false') fail('aria-expanded');
    return shown;
  };
  await other.locator('.fold-toggle').click();
  await repoBox.locator('.repo-head h2').click();                 // the header itself
  step('folded, the counts stay: ' + (await foldedState()));
  await page.evaluate(() => { document.querySelector('#groups > *').dataset.before = 'redraw'; });
  await page.locator('#filter').fill('o');
  await page.locator('#filter').fill('');
  await page.waitForFunction(() => !document.querySelector('#groups [data-before]') &&
    document.querySelector('#groups .group'));
  await foldedState();
  step('a redraw keeps them folded');
  await page.evaluate(() => document.getElementById('toast').classList.remove('show'));
  await page.screenshot({ path: join(outDir, 'index-folded.png'), fullPage: true });
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.screenshot({ path: join(outDir, 'index-folded-dark.png'), fullPage: true });
  await page.setViewportSize({ width: 375, height: 812 });
  await fits(375);
  await page.screenshot({ path: join(outDir, 'index-folded-phone.png'), fullPage: true });
  await page.emulateMedia({ colorScheme: 'light' });
  await page.setViewportSize({ width: 1100, height: 900 });
  await page.reload();
  await page.waitForSelector('#groups .group');
  await foldedState();
  step('a reload keeps them folded (localStorage)');
  await repoBox.locator('.repo-head .fold-toggle').click();
  await other.locator('.fold-toggle').click();
  if ((await isFolded(other)) || (await isFolded(repoBox)) ||
      !(await other.locator('.doc', { hasText: 'Echo' }).isVisible())) fail('unfold');
  const kept = await page.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith('docpin.folded.')));
  if (kept.length) fail('storage after unfolding: ' + JSON.stringify(kept));
  step('unfolded: the documents are back, nothing left in the storage');

  // Without storage (private window, blocked site data): folding still works.
  const bare = await browser.newPage({ viewport: { width: 1100, height: 900 } });
  bare.on('pageerror', (e) => errors.push('no storage: ' + e.message));
  await bare.addInitScript(() => {
    Object.defineProperty(window, 'localStorage', { get() { throw new Error('storage denied'); } });
  });
  await bare.goto(base + '/');
  await bare.waitForSelector('#groups .group');
  const bareOther = bare.locator('#groups .group', { has: bare.locator('h3', { hasText: 'Other session' }) });
  await bareOther.locator('.fold-toggle').click();
  await bare.locator('#filter').fill('o');
  await bare.locator('#filter').fill('');
  if (!(await bareOther.evaluate((n) => n.classList.contains('folded')))) fail('no storage: not folded');
  await bare.close();
  step('without storage, a group folds and stays folded across a redraw');

  // Cleanup files (2026-10-19), in the header of the documents without a
  // session: Golf goes; Hotel, delivered (the session is on it), stays.
  const unknownGroup = page.locator('#groups .group.unknown');
  const cleanupButton = unknownGroup.getByRole('button', { name: 'Cleanup files' });
  if (await cleanupButton.isDisabled()) fail('Cleanup files disabled with a document to clean');
  await unknownGroup.screenshot({ path: join(outDir, 'index-unknown-group.png') });
  await page.setViewportSize({ width: 375, height: 812 });
  await unknownGroup.screenshot({ path: join(outDir, 'index-unknown-group-phone.png') });
  await page.setViewportSize({ width: 1100, height: 900 });
  await cleanupButton.click();
  await page.waitForSelector('#cleanup[open]');
  if (await isFolded(unknownGroup)) fail('the Cleanup button folded the group');
  const cleanupText = await page.locator('#cleanup-text').textContent();
  const cleanupItems = await page.locator('#cleanup-list li').allTextContents();
  const cleanupKept = await page.locator('#cleanup-kept').textContent();
  const cleanupLabel = await page.locator('#cleanup-confirm').textContent();
  if (cleanupText !== '1 document leaves the list now, with its notes. Its file stays on disk for 30 ' +
        'days, then the daemon deletes it, unless written again or listed again before.' ||
      JSON.stringify(cleanupItems) !== '["Golf docs/g.html"]' || cleanupLabel !== 'Unmanage 1 document' ||
      cleanupKept !== '1 protected document stays: a session listens or is on it, or notes wait to be sent.') {
    fail('cleanup confirmation: ' + JSON.stringify([cleanupText, cleanupItems, cleanupKept, cleanupLabel]));
  }
  step('Cleanup files asks first, with the count: ' + cleanupLabel + ' | ' + cleanupKept);
  await page.screenshot({ path: join(outDir, 'index-cleanup.png') });
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.screenshot({ path: join(outDir, 'index-cleanup-dark.png') });
  await page.setViewportSize({ width: 375, height: 812 });
  await fits(375);
  await page.screenshot({ path: join(outDir, 'index-cleanup-phone.png') });
  await page.emulateMedia({ colorScheme: 'light' });
  await page.setViewportSize({ width: 1100, height: 900 });
  await page.locator('#cleanup-cancel').click();
  await page.waitForFunction(() => !document.getElementById('cleanup').open);
  if (!(await page.locator('.doc', { hasText: 'Golf' }).count())) fail('Cancel cleaned up');
  step('Cancel changes nothing');
  await cleanupButton.click();
  await page.waitForSelector('#cleanup[open]');
  await page.locator('#cleanup-confirm').click();
  await page.waitForFunction(() => !document.getElementById('cleanup').open &&
    document.getElementById('message').textContent.startsWith('1 document(s) without a known session unmanaged'));
  await page.waitForFunction(() => !document.getElementById('groups').textContent.includes('Golf'));
  if (!(await page.locator('.doc', { hasText: 'Hotel' }).count())) fail('Cleanup took a protected document');
  if (!(await cleanupButton.isDisabled())) fail('Cleanup files still offered with nothing to clean');
  step('Cleanup files: ' + (await page.locator('#message').textContent()));

  // -- Cleanup session and Rename (2026-12-14) ---------------------------------
  // A closed session has both; an open one says why in their place; a session
  // whose conversation is not on this machine has Cleanup session, no Rename.
  // -- the controls of a group header never cover its text (2026-12-14) -----
  // Measured on the page itself, at several widths. The text of the kicker and
  // of the title is measured where it is drawn (its Range), not by its box: a
  // kicker squeezed by the tools keeps its box and overflows its text. The
  // facts are measured by their chips. No control of .group-tools may overlap one.
  const headerClashes = () => page.evaluate(() => {
    const hit = (a, b) => a.left < b.right - 0.5 && b.left < a.right - 0.5 &&
      a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5;
    const drawn = (node) => {
      const range = document.createRange();
      range.selectNodeContents(node);
      return [...range.getClientRects()].filter((r) => r.width > 0 && r.height > 0);
    };
    const clashes = [];
    let pairs = 0;
    for (const section of document.querySelectorAll('#groups .group')) {
      const name = section.querySelector('h3').textContent;
      const texts = [];
      const kicker = section.querySelector('.group-kicker');
      if (kicker) for (const r of drawn(kicker)) texts.push(['kicker', r]);
      for (const r of drawn(section.querySelector('h3'))) texts.push(['title', r]);
      const meta = section.querySelector('.group-meta');
      if (meta) for (const chip of meta.children) texts.push(['facts', chip.getBoundingClientRect()]);
      for (const tool of section.querySelectorAll('.group-tools > *')) {
        const box = tool.getBoundingClientRect();
        for (const [what, r] of texts) {
          pairs += 1;
          if (hit(box, r)) clashes.push(name + ': "' + tool.textContent.trim() + '" over the ' + what);
        }
      }
    }
    return { clashes, pairs };
  });
  const widths = [390, 480, 600, 719, 720, 900, 1100];
  const clashes = [];
  let measured = 0;
  for (const width of widths) {
    await page.setViewportSize({ width, height: 900 });
    const found = await headerClashes();
    measured += found.pairs;
    for (const clash of found.clashes) clashes.push(width + ' px, ' + clash);
  }
  await page.setViewportSize({ width: 1100, height: 900 });
  if (!measured) fail('no control and text measured: the check would see nothing');
  if (clashes.length) fail('a control of a group header covers its text: ' + clashes.join(' | '));
  step('no control of a group header covers its kicker, title or facts, at ' + widths.join(', ') +
    ' px (' + measured + ' pairs measured)');

  // -- a session header is no taller than before 0.13.0 (2026-12-15) ---------
  // "the header must hold in the same vertical space as before": last used,
  // Cleanup session and Rename, or the line of an open session, add no height.
  // The reference is the same header without them, measured in place (a copy
  // that drops what 0.13.0 added), at every width where the tools share the
  // title's rows; a long title, that a squeezed column would wrap. Under 720 px
  // the tools take a row of their own, and the line of an open session must
  // still hold on one line inside its header.
  const tall = await browser.newPage({ viewport: { width: 1200, height: 900 } });
  tall.on('pageerror', (e) => errors.push(e.message));
  const LONG_TITLE = 'Delegation command and attaching the documents';
  await tall.route('**/api/docs', async (route) => {
    const data = await (await route.fetch()).json();
    for (const g of data.sessions) if (g.session_id === 's-live' || g.session_id === 's-other') g.title = LONG_TITLE;
    await route.fulfill({ json: data });
  });
  await tall.goto(base + '/');
  await tall.waitForSelector('#groups .group[data-session="s-other"] .cleanup-session');
  const heights = (sessions) => tall.evaluate((ids) => ids.map((id) => {
    const head = document.querySelector('#groups .group[data-session="' + id + '"] > .group-head');
    const copy = head.cloneNode(true);
    for (const added of copy.querySelectorAll('.session-tools, .session-open-hint, .cleanup-session, ' +
      '.rename-session, .group-when')) added.remove();
    for (const chip of copy.querySelectorAll('.chip')) if (chip.textContent.startsWith('last used')) chip.remove();
    head.after(copy);
    const reference = copy.getBoundingClientRect().height;
    copy.remove();
    const hint = head.querySelector('.session-open-hint');
    const box = head.getBoundingClientRect();
    const line = hint && hint.getBoundingClientRect();
    return { id, height: head.getBoundingClientRect().height, reference,
      hintLines: hint ? hint.getClientRects().length : 0,
      hintHeight: line ? line.height : 0,
      hintLineHeight: hint ? parseFloat(getComputedStyle(hint).lineHeight) : 0,
      hintInside: !line || (line.left >= box.left && line.right <= box.right) };
  }), sessions);
  const taller = [];
  for (const width of [1500, 1200, 955, 720, 390]) {
    await tall.setViewportSize({ width, height: 900 });
    for (const m of await heights(['s-live', 's-other'])) {
      if (width >= 720 && m.height > m.reference + 0.5) {
        taller.push(width + ' px, ' + m.id + ': ' + m.height + ' px, ' + m.reference + ' px without the 0.13.0 additions');
      }
      if (m.id === 's-live' && (m.hintLines !== 1 || m.hintHeight > m.hintLineHeight + 0.5 || !m.hintInside)) {
        taller.push(width + ' px, the line of the open session: ' + JSON.stringify(m));
      }
    }
  }
  await tall.close();
  if (taller.length) fail('a session header grew: ' + taller.join(' | '));
  step('a session header keeps the height it had before 0.13.0 at 1500, 1200, 955 and 720 px, ' +
    'and the line of an open session holds on one line down to 390 px');

  const goneGroup = group('Gone session');
  const goneIds = await goneGroup.locator('.doc').evaluateAll((nodes) => nodes.map((n) => n.dataset.id));
  if (goneIds.length !== 2) fail('Gone session holds ' + goneIds.length + ' documents, not 2');
  const openHint = await group('Live session').locator('.session-open-hint').allTextContents();
  if (JSON.stringify(openHint) !== JSON.stringify(['Close it to clean it up or rename it']) ||
      (await group('Live session').locator('.cleanup-session, .rename-session').count())) {
    fail('the open session offers Cleanup session or Rename: ' + JSON.stringify(openHint));
  }
  step('an open session has neither Cleanup session nor Rename: ' + openHint[0]);
  const lastUsed = await group('Other session').locator('.group-top .group-when').allTextContents();
  if (lastUsed.length !== 1 || !/^last used \d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(lastUsed[0])) {
    fail('last used, on the kicker line: ' + JSON.stringify(lastUsed));
  }
  step('a closed session shows when it was last used: ' + lastUsed[0]);

  const noConv = await browser.newPage({ viewport: { width: 1100, height: 900 } });
  noConv.on('pageerror', (e) => errors.push(e.message));
  await noConv.route('**/api/docs', async (route) => {
    const data = await (await route.fetch()).json();
    for (const g of data.sessions) if (g.session_id === 's-other') g.resumable = false;
    await route.fulfill({ json: data });
  });
  await noConv.goto(base + '/');
  await noConv.waitForSelector('#groups .group');
  const otherNoConv = noConv.locator('#groups .group', { has: noConv.locator('h3', { hasText: 'Other session' }) });
  if ((await otherNoConv.locator('.rename-session').count()) || !(await otherNoConv.locator('.cleanup-session').count())) {
    fail('a session with no conversation here offers Rename, or lacks Cleanup session');
  }
  await otherNoConv.locator('.cleanup-session').click();
  await noConv.waitForSelector('#cleanup-session[open]');
  const noConvText = await noConv.locator('#cleanup-session-text').textContent();
  if (!/^\d+ files? deleted from the disk now \(no conversation of it on this machine\)\. This cannot be undone\.$/.test(noConvText)) {
    fail('a session with no conversation here, its Cleanup session text: ' + noConvText);
  }
  const noConvLabel = await noConv.locator('#cleanup-session-confirm').textContent();
  const noConvFiles = noConvText.match(/^(\d+) files? deleted/)[1];
  if (noConvLabel !== 'Delete ' + noConvFiles + (noConvFiles === '1' ? ' file' : ' files')) {
    fail('a session with no conversation here, its confirmation says: ' + noConvLabel);
  }
  await noConv.close();
  step('a session with no conversation here: Cleanup session, no Rename, and its text: ' + noConvText);

  const beforeGone = await page.evaluate(() => [...document.querySelectorAll('#groups .doc')].map((n) => n.dataset.id));
  await goneGroup.getByRole('button', { name: 'Cleanup session' }).click();
  await page.waitForSelector('#cleanup-session[open]');
  const goneDialog = await page.evaluate(() => ['cleanup-session-title', 'cleanup-session-text',
    'cleanup-session-notes', 'cleanup-session-confirm', 'cleanup-session-hint']
    .map((id) => document.getElementById(id).textContent));
  const goneItems = await page.locator('#cleanup-session-list li').allTextContents();
  const wantText = '2 files deleted from the disk now, and the conversation s-gone removed: ' +
    'claude --resume will no longer list it. This cannot be undone.';
  if (goneDialog[0] !== 'Clean up the session Gone session' || goneDialog[1] !== wantText ||
      goneDialog[2] !== '1 document with notes not sent: they are lost.' ||
      goneDialog[3] !== 'Delete 2 files and the conversation' ||
      goneDialog[4] !== 'Nothing is deleted until you confirm.' || goneItems.length !== 2) {
    fail('session cleanup confirmation: ' + JSON.stringify([goneDialog, goneItems]));
  }
  step('Cleanup session asks first: ' + goneDialog[0] + ' | ' + goneDialog[2]);
  await page.evaluate(() => document.getElementById('toast').classList.remove('show'));
  await page.screenshot({ path: join(outDir, 'index-session-cleanup.png') });
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.screenshot({ path: join(outDir, 'index-session-cleanup-dark.png') });
  await page.setViewportSize({ width: 390, height: 844 });
  await fits(390);
  await page.screenshot({ path: join(outDir, 'index-session-cleanup-phone.png') });
  await page.emulateMedia({ colorScheme: 'light' });
  await page.setViewportSize({ width: 1100, height: 900 });
  await page.locator('#cleanup-session-cancel').click();
  await page.waitForFunction(() => !document.getElementById('cleanup-session').open);
  if (!(await goneGroup.count()) || (await page.locator('.doc', { hasText: 'Kilo' }).count()) !== 1) {
    fail('Cancel changed the session');
  }
  step('Cancel changes nothing');
  await goneGroup.getByRole('button', { name: 'Cleanup session' }).click();
  await page.waitForSelector('#cleanup-session[open]');
  await page.locator('#cleanup-session-confirm').click();
  await page.waitForFunction(() => !document.getElementById('cleanup-session').open &&
    document.getElementById('message').textContent.startsWith('Session s-gone cleaned up: 2 file(s) deleted'));
  await page.waitForFunction(() => ![...document.querySelectorAll('#groups .group h3')]
    .some((h) => h.textContent === 'Gone session'));
  const afterGone = await page.evaluate(() => [...document.querySelectorAll('#groups .doc')].map((n) => n.dataset.id));
  const keptIds = beforeGone.filter((id) => !goneIds.includes(id)).sort();
  if (JSON.stringify(afterGone.slice().sort()) !== JSON.stringify(keptIds)) {
    fail('a session cleanup touched another group: ' + JSON.stringify([beforeGone, afterGone]));
  }
  step('session cleanup: ' + (await page.locator('#message').textContent()) + '; every other document stays');

  await group('Other session').locator('.rename-session').click();
  await page.waitForSelector('#rename-session[open]');
  const prefilled = await page.locator('#rename-session-input').inputValue();
  if (prefilled !== 'Other session') fail('Rename not pre-filled with the title: ' + prefilled);
  await page.locator('#rename-session-input').fill('');
  await page.locator('#rename-session-confirm').click();
  await page.waitForFunction(() => document.getElementById('rename-session-hint').classList.contains('problem'));
  const refused = await page.locator('#rename-session-hint').textContent();
  if (refused !== 'the title is empty' || !(await page.locator('#rename-session').evaluate((n) => n.open))) {
    fail('an empty title: ' + refused);
  }
  await page.screenshot({ path: join(outDir, 'index-session-rename.png') });
  step('an empty title is refused in the box, which stays open: ' + refused);
  await page.locator('#rename-session-input').fill('Renamed session');
  await page.locator('#rename-session-confirm').click();
  await page.waitForFunction(() => !document.getElementById('rename-session').open);
  await page.waitForFunction(() => [...document.querySelectorAll('#groups .group h3')]
    .some((h) => h.textContent === 'Renamed session'));
  const oldTitles = await page.locator('#groups .group h3').allTextContents();
  if (oldTitles.includes('Other session')) fail('the old title is still shown: ' + JSON.stringify(oldTitles));
  const renamed = await page.locator('#message').textContent();
  if (renamed !== 'Session s-other renamed: Renamed session') fail('rename message: ' + renamed);
  step('Rename: ' + renamed);

  await page.getByRole('button', { name: 'Restart daemon' }).click();
  await page.waitForFunction(() => document.getElementById('message').textContent.startsWith('Restart asked'));
  await page.getByRole('button', { name: 'Stop daemon' }).click();
  await page.waitForFunction(() => document.getElementById('message').textContent.startsWith('Stop asked'));
  step('daemon buttons answered; dialogs: ' + dialogs.length);
  if (dialogs.length !== 5) {
    fail('expected 5 confirmations (unmanage, delete, remove folder, exclude folder, stop), got ' +
         dialogs.length);
  }

  await page.setViewportSize({ width: 390, height: 844 });
  await fits(390);
  step('still fits at 390 px');

  // A daemon up to date shows no banner; one older than the page (it says
  // neither `stale` nor any repository) gets the banner, and the sessions
  // listed flat rather than under made-up folders.
  if (await page.locator('#stale').isVisible()) fail('stale banner shown by a fresh daemon');
  const old = await browser.newPage({ viewport: { width: 1100, height: 900 } });
  old.on('pageerror', (e) => errors.push(e.message));
  await old.route('**/api/docs', async (route) => {
    const data = await (await route.fetch()).json();
    delete data.stale;
    for (const group of data.sessions) {
      for (const field of ['repo', 'repo_label', 'is_repo']) delete group[field];
    }
    await route.fulfill({ json: data });
  });
  await old.goto(base + '/');
  await old.waitForSelector('#groups .group');
  if (!(await old.locator('#stale').isVisible())) fail('no stale banner for an older daemon');
  if (await old.locator('#groups .repo').count()) fail('repository sections made up for an older daemon');
  if (!(await old.locator('#groups > .group').count())) fail('no session listed for an older daemon');
  await old.close();
  step('an older daemon: banner shown, sessions listed flat');

  // Drag and drop (2026-12-14). A document dragged onto a session group goes
  // under that session, as Attach to session… does; a group that does not take
  // it refuses the gesture. Before this block the page holds: Live session
  // (open) with Alpha, Renamed session (closed, resumable) with Echo, and the
  // documents without a session with Hotel. test_browser.py checks the registry.
  {
    await page.setViewportSize({ width: 1100, height: 900 });
    const postPath = new RegExp('^/api/docs/[^/]+/session$');
    const countPosts = (list) => (r) => {
      if (r.method() === 'POST' && postPath.test(new URL(r.url()).pathname)) list.push(r.url());
    };
    const posts = [];
    page.on('request', countPosts(posts));
    const docNamed = (name, p = page) => p.locator('#groups .doc', {
      has: p.locator('a.title', { hasText: new RegExp('^' + name + '$') }),
    });
    const groupOn = (p, title) => p.locator('#groups .group', { has: p.locator('h3', { hasText: title }) });
    const renamed = groupOn(page, 'Renamed session');
    const unknownGroup = page.locator('#groups .group.unknown');
    const UNKNOWN = 'documents without a known session';
    const S0 = [['Live session', ['Alpha']], ['Renamed session', ['Echo']], [UNKNOWN, ['Hotel']]];
    const S1 = [['Renamed session', ['Echo']], [UNKNOWN, ['Alpha', 'Hotel']]];
    const S2 = [['Renamed session', ['Echo', 'Hotel']], [UNKNOWN, ['Alpha']]];
    const byTitle = (a, b) => (a.title < b.title ? -1 : a.title > b.title ? 1 : 0);
    const shape = (groups) => groups.map(([title, docs]) => ({ title, docs: docs.slice().sort() })).sort(byTitle);
    // Waits until the page shows these groups, each with its documents, sorted.
    const settle = (p, groups) => p.waitForFunction((expected) => {
      const order = (a, b) => (a.title < b.title ? -1 : a.title > b.title ? 1 : 0);
      const now = [...document.querySelectorAll('#groups .group')].map((s) => ({
        title: s.querySelector('h3').textContent,
        docs: [...s.querySelectorAll('.doc a.title')].map((a) => a.textContent).sort(),
      })).sort(order);
      return JSON.stringify(now) === JSON.stringify(expected);
    }, shape(groups), { timeout: 8000 }).then(() => true, () => false);
    const shownGroups = (p) => p.evaluate(() => [...document.querySelectorAll('#groups .group')].map((s) => [
      s.querySelector('h3').textContent, [...s.querySelectorAll('.doc a.title')].map((a) => a.textContent)]));
    const lit = (p, title) => p.waitForFunction((t) => [...document.querySelectorAll('.group.drop-target h3')]
      .some((h) => h.textContent === t), title, { timeout: 5000 }).then(() => true, () => false);
    // Records every dragover over a group: its title, whether the group took it
    // (preventDefault) and the dropEffect it set. A recorder that never sees a
    // dragover would prove nothing, so the callers check the list is not empty.
    const watchDrops = (p) => p.evaluate(() => {
      window.__over = [];
      document.addEventListener('dragover', (e) => {
        const section = e.target instanceof Element ? e.target.closest('#groups .group') : null;
        if (section) {
          window.__over.push([section.querySelector('h3').textContent, e.defaultPrevented, e.dataTransfer.dropEffect]);
        }
      });
    });
    const overs = (p, title) => p.evaluate((t) => (window.__over || []).filter(([g]) => g === t), title);
    // The mouse holds a drag: down on the source, moved onto the header of the target.
    // The dragover of the last steps of a move reaches the page only with the next
    // move (measured 2026-12-15: with a shorter header, the whole path over the
    // target was lost and the drop zone never heard of the drag). A hand held over
    // the target keeps sending them: the hold moves by a pixel until the target
    // has seen one, at most 20 times.
    const holdOver = async (p, source, target) => {
      await source.hover();
      await p.mouse.down();
      await target.scrollIntoViewIfNeeded();
      const box = await target.boundingBox();
      if (!box) fail('a group to drop on is not on the page');
      const x = box.x + box.width / 2;
      const y = box.y + 40;
      const seen = target.evaluate((node) => new Promise((resolve) =>
        node.addEventListener('dragover', () => resolve(true), { once: true }))).catch(() => false);
      await p.mouse.move(x, y, { steps: 12 });
      const pause = () => new Promise((resolve) => setTimeout(() => resolve(false), 50));
      for (let i = 1; i <= 20 && !(await Promise.race([seen, pause()])); i += 1) {
        await p.mouse.move(x + (i % 2), y);
      }
    };
    const filterTo = (p, text) => p.evaluate((t) => {
      const input = document.getElementById('filter');
      input.value = t;
      input.dispatchEvent(new Event('input'));
    }, text);
    const nextPoll = (p) => p.waitForResponse((r) => r.url().endsWith('/api/docs') && r.request().method() === 'GET');

    if (!(await settle(page, S0))) fail('before the drags: ' + JSON.stringify(await shownGroups(page)));
    await watchDrops(page);

    // 1. Alpha, a document of an open session, onto the documents without a session: detached there.
    await docNamed('Alpha').locator('.meta').dragTo(unknownGroup);
    if (!(await settle(page, S1))) fail('dropped on the documents without a session: ' + JSON.stringify(await shownGroups(page)));
    step('dropped on the documents without a session, Alpha is detached there');

    // 2. Hotel onto Renamed session, closed and resumable. Held over the group:
    // the group is highlighted, the page is not redrawn under the pointer (the
    // filter below hides every row, and the dragged row must stay), then the
    // drop attaches Hotel to it.
    await docNamed('Hotel').evaluate((row) => { window.__dragRow = row; });
    await holdOver(page, docNamed('Hotel').locator('.meta'), renamed);
    if (!(await lit(page, 'Renamed session'))) fail('no highlight on the group that takes Hotel');
    if (!(await page.evaluate(() => document.body.classList.contains('dragging')))) fail('no dragging class during the drag');
    await filterTo(page, 'no such document');
    const kept = await page.evaluate(() => window.__dragRow.isConnected);
    await filterTo(page, '');
    if (!kept) fail('the page redrew during a drag: the dragged row was replaced');
    await page.screenshot({ path: join(outDir, 'index-drag.png') });
    await page.mouse.up();
    if (!(await settle(page, S2))) fail('dropped on Renamed session: ' + JSON.stringify(await shownGroups(page)));
    const says = await page.locator('#message').textContent();
    if (!says.startsWith('Hotel attached to Renamed session')) fail('the drop says: ' + says);
    if (await renamed.evaluate((n) => n.classList.contains('folded'))) fail('the drop folded the group it landed on');
    if (!(await overs(page, 'Renamed session')).some(([, taken, effect]) => taken && effect === 'move')) {
      fail('Renamed session never took the drop');
    }
    step('dropped on a closed, resumable session, Hotel is under it, the group not folded: ' + says);

    // 3. A drag that starts on a link or on a button moves nothing, even over a
    // group that would take the document: no request, no picker.
    posts.length = 0;
    const alpha = docNamed('Alpha');
    const polled = nextPoll(page);
    await alpha.locator('a.title').dragTo(renamed);
    await polled;
    if (posts.length) fail('a drag that started on a link sent ' + posts.length + ' request(s)');
    if (!(await settle(page, S2))) fail('a drag that started on a link moved a document: ' + JSON.stringify(await shownGroups(page)));
    const polledAgain = nextPoll(page);
    await alpha.getByRole('button', { name: 'Attach to session…' }).dragTo(renamed);
    await polledAgain;
    if (posts.length) fail('a drag that started on a button sent ' + posts.length + ' request(s)');
    if (!(await settle(page, S2))) fail('a drag that started on a button moved a document: ' + JSON.stringify(await shownGroups(page)));
    if (await page.locator('#picker').evaluate((d) => d.open)) fail('a drag from a button opened the picker');
    step('a drag that starts on a link or a button moves nothing');

    // 4. A session that cannot be resumed here (its conversation is refused, here
    // a route stands in for it) refuses Alpha: the drag reaches the group, which
    // is not highlighted, answers dropEffect none and takes no drop; nothing is sent.
    const refusing = await browser.newPage({ viewport: { width: 1100, height: 900 } });
    refusing.on('pageerror', (e) => errors.push(e.message));
    const refusedPosts = [];
    refusing.on('request', countPosts(refusedPosts));
    await refusing.route('**/api/docs', async (route) => {
      const data = await (await route.fetch()).json();
      for (const g of data.sessions) if (g.session_id === 's-other') g.resumable = false;
      await route.fulfill({ json: data });
    });
    await refusing.goto(base + '/');
    await refusing.waitForSelector('#groups .group');
    await watchDrops(refusing);
    const refuses = groupOn(refusing, 'Renamed session');
    await holdOver(refusing, docNamed('Alpha', refusing).locator('.meta'), refuses);
    const reached = await refusing.waitForFunction(() => (window.__over || []).some(([t]) => t === 'Renamed session'),
      null, { timeout: 5000 }).then(() => true, () => false);
    if (!reached) fail('the drag never reached the group that refuses it: nothing was tested');
    if (await refuses.evaluate((n) => n.classList.contains('drop-target'))) fail('a group that refuses a document is highlighted');
    const refusedOver = await overs(refusing, 'Renamed session');
    if (refusedOver.some(([, taken, effect]) => taken || effect !== 'none')) {
      fail('a refused drop is allowed: ' + JSON.stringify(refusedOver));
    }
    const polledRefusing = nextPoll(refusing);
    await refusing.mouse.up();
    await polledRefusing;
    if (refusedPosts.length) fail('a refused document was sent to the server');
    if (!(await settle(refusing, S2))) fail('the refused document moved: ' + JSON.stringify(await shownGroups(refusing)));
    await refusing.close();
    step('a session that cannot be resumed refuses the drop: no highlight, cursor none, nothing sent');
  }
  if (errors.length) fail('page errors: ' + errors.join(' | '));
  step('no page error');
} finally {
  await browser.close();
}

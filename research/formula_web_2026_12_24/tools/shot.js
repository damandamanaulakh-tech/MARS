// node shot.js <html> <png> [dark]: open the page, fail on any script error, try a rule, open a row and a buy, take a picture
const { chromium } = require('playwright');
(async () => {
  const [html, png, dark] = process.argv.slice(2);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1280, height: 900 }, colorScheme: dark ? 'dark' : 'light' });
  const errs = []; p.on('pageerror', e => errs.push(String(e))); p.on('console', m => m.type() === 'error' && errs.push(m.text()));
  await p.goto('file://' + html);
  await p.click('#openall');
  const rows = await p.locator('tr.f').count();
  await p.locator('details.stage tr.f button[data-try]').first().click();
  await p.locator('details.stage tr.f').nth(1).locator('td').first().click();
  await p.locator('tr.buy').first().click();
  const kept = await p.locator('#wres table').first().innerText();
  const wide = await p.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  await p.screenshot({ path: png, fullPage: true });
  console.log(JSON.stringify({ rows, kept, wide, errs }));
  await b.close();
  if (errs.length) process.exit(1);
})();

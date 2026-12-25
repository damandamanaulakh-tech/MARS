// node shot2.js <html> <png> <width> [dark]: picture at a given width, fails on script errors, says whether the page is wider than the screen
const { chromium } = require('playwright');
(async () => {
  const [html, png, width, dark] = process.argv.slice(2);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: +width, height: 900 }, colorScheme: dark ? 'dark' : 'light' });
  const errs = []; p.on('pageerror', e => errs.push(String(e)));
  await p.goto('file://' + html);
  await p.locator('details.stage summary').first().click();
  await p.locator('button[data-try]').first().click();
  const wide = await p.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
  await p.screenshot({ path: png, clip: { x: 0, y: 0, width: +width, height: 1500 } });
  console.log(JSON.stringify({ wide, errs })); await b.close(); if (errs.length) process.exit(1);
})();

// node shot3.js <html> <png>: the top of the page with one stage open, at 1280; says how long the first draw took
const { chromium } = require('playwright');
(async () => {
  const [html, png] = process.argv.slice(2);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1280, height: 900 } });
  const errs = []; p.on('pageerror', e => errs.push(String(e)));
  const t0 = Date.now(); await p.goto('file://' + html); const load = Date.now() - t0;
  const stages = await p.locator('details.stage').count();
  await p.locator('details.stage summary').nth(1).click();
  const t1 = Date.now(); await p.locator('[data-seg]').nth(2).click(); const redraw = Date.now() - t1;
  await p.locator('[data-seg]').first().click();
  await p.screenshot({ path: png, clip: { x: 0, y: 0, width: 1280, height: 2600 } });
  const size = require('fs').statSync(html).size;
  console.log(JSON.stringify({ load, redraw, stages, size, errs })); await b.close(); if (errs.length) process.exit(1);
})();

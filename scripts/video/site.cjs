// Four pictures of the website for the film: its opening, the live chip, the
// bus stopped by a visitor, and the answer after typing 42. site.json says
// where the button and the field are.
//   node scripts/video/site.cjs [url]
const { chromium } = require('playwright');
const fs = require('fs'), path = require('path');
const out = path.join(__dirname, '..', '..', 'demos', 'video', 'out');
(async () => {
  const browser = await chromium.launch(), size = { width: 1640, height: 745 };
  const page = await browser.newPage({ viewport: size, deviceScaleFactor: 1.6 });
  await page.goto(process.argv[2] || 'https://vigneshnagarajan.me/Chameleon-ASIC/');
  await page.waitForTimeout(2500);
  const shot = n => page.screenshot({ path: path.join(out, `site${n}.png`) });
  const middle = async at => { const b = await page.locator(at).boundingBox(); return [b.x + b.width / 2, b.y + b.height / 2]; };
  await shot(0);
  await page.waitForSelector('#mine:not([hidden])');
  await page.evaluate(() => { window.scrollTo(0, document.getElementById('mine').getBoundingClientRect().top + scrollY - 235); });
  await page.waitForTimeout(400);
  const stop = await middle('#mine');
  await shot(1);
  await page.click('#mine');
  await page.waitForSelector('#edit:not([hidden])', { timeout: 60000 });
  await page.waitForTimeout(700);
  const input = await middle('#value');
  await shot(2);
  await page.locator('#value').pressSequentially('42');
  await page.click('#edit button');
  await page.waitForFunction(() => document.getElementById('answer').textContent === '42', null, { timeout: 60000 });
  await page.waitForTimeout(800);
  await shot(3);
  fs.writeFileSync(path.join(out, 'site.json'), JSON.stringify({ width: size.width, stop, input }));
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });

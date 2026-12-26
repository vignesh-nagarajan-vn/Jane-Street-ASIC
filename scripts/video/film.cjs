// Render demos/video/film/film.js to a silent video, or to single pictures.
//   node scripts/video/film.cjs timing.json out.mp4 ffmpeg [from] [to]
//   node scripts/video/film.cjs timing.json folder stills 12.5,40,...
// timing.json: [{start, total, beats: [second of each sentence]}]
const { chromium } = require('playwright');
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path');
const root = path.join(__dirname, '..', '..'), film = path.join(root, 'demos', 'video', 'film'), made = path.join(root, 'demos', 'video', 'out');
const FPS = 30, WORKERS = +process.env.FILM_WORKERS || 5;
const [timingFile, out, mode, a, b] = process.argv.slice(2);
const timing = JSON.parse(fs.readFileSync(timingFile, 'utf8'));
const end = timing[timing.length - 1].start + timing[timing.length - 1].total;
const url = (file, type) => fs.existsSync(file) ? `data:${type};base64,${fs.readFileSync(file).toString('base64')}` : null;

async function stage() {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
  page.on('pageerror', e => { console.error(String(e)); process.exitCode = 1; });
  await page.setContent('<canvas id="film" width="1920" height="1080"></canvas>');
  const images = {
    logo: url(path.join(root, 'docs', 'logo.svg'), 'image/svg+xml').replace(/^.*$/, () => 'data:image/svg+xml;base64,' + Buffer.from(
      fs.readFileSync(path.join(root, 'docs', 'logo.svg'), 'utf8').replace('width="46" height="38"', 'width="920" height="760"').replace('#5445db', '#8b7bff')).toString('base64')),
    die: url(path.join(made, 'die.png'), 'image/png'), ...Object.fromEntries([0, 1, 2, 3].map(n => [`site${n}`, url(path.join(made, `site${n}.png`), 'image/png')])),
  };
  await page.evaluate(async ([data, timing, images, site]) => {
    window.SITE = site; window.DATA = data; window.TIMING = timing; window.IMAGES = {};
    for (const [name, src] of Object.entries(images)) if (src) { const im = new Image(); im.src = src; await im.decode(); window.IMAGES[name] = im; }
  }, [JSON.parse(fs.readFileSync(path.join(film, 'data.json'), 'utf8')), timing, images, JSON.parse(fs.readFileSync(path.join(made, 'site.json'), 'utf8'))]);
  await page.addScriptTag({ path: path.join(film, 'film.js') });
  return { browser, page };
}

(async () => {
  for (const [name, by] of [['die.png', 'render.sh die'], ['site.json', 'site.cjs']]) if (!fs.existsSync(path.join(made, name))) { console.error(`${name} is missing: scripts/video/${by}`); process.exit(1); }
  if (mode === 'stills') {
    const { browser, page } = await stage();
    for (const t of a.split(',')) fs.writeFileSync(path.join(out, `${(+t).toFixed(1).padStart(6, '0')}.jpg`), Buffer.from(await page.evaluate(t => window.frame(t), +t), 'base64'));
    await browser.close();
    return;
  }
  const first = Math.round((+a || 0) * FPS), last = Math.round((b ? Math.min(+b, end) : end) * FPS), each = Math.ceil((last - first) / WORKERS);
  const parts = await Promise.all(Array.from({ length: WORKERS }, async (_, w) => {
    const from = first + w * each, to = Math.min(last, from + each), file = `${out}.${w}.mp4`;
    if (from >= to) return null;
    const { browser, page } = await stage();
    const ff = spawn(mode, ['-y', '-v', 'error', '-f', 'image2pipe', '-c:v', 'mjpeg', '-framerate', FPS, '-i', '-', '-vf',
      'scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv',
      '-c:v', 'libx264', '-preset', 'fast', '-crf', '19', '-threads', '2', file].map(String), { stdio: ['pipe', 'inherit', 'inherit'] });
    const closed = new Promise((done, fail) => ff.on('close', code => code ? fail(new Error(`ffmpeg ${code}`)) : done()));
    for (let f = from; f < to; f++) {
      const jpg = Buffer.from(await page.evaluate(t => window.frame(t), f / FPS), 'base64');
      if (!ff.stdin.write(jpg)) await new Promise(done => ff.stdin.once('drain', done));
    }
    ff.stdin.end(); await closed; await browser.close();
    return file;
  }));
  fs.writeFileSync(`${out}.txt`, parts.filter(Boolean).map(p => `file '${path.basename(p)}'\n`).join(''));
})().catch(e => { console.error(e); process.exit(1); });

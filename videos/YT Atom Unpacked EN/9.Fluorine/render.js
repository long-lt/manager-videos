const { chromium } = require('playwright');
const fs = require('fs');
const FPS = 30, DUR = 29, TOTAL = FPS * DUR;
const url = 'file://' + process.cwd() + '/video.html';
const mode = process.argv[2] || 'frames';

async function open(b, w, h) {
  const p = await b.newPage({ viewport: { width: w, height: h } });
  await p.goto(url);
  await p.evaluate(() => document.fonts.ready);
  return p;
}

(async () => {
  const b = await chromium.launch();
  if (mode === 'thumb') {
    for (const [m, w, h, f] of [['v', 1080, 1920, 'thumb_v.jpg'], ['h', 1280, 720, 'thumb_h.jpg']]) {
      const p = await open(b, w, h);
      await p.evaluate(x => window.renderThumb(x), m);
      await p.waitForTimeout(200);
      await p.screenshot({ path: f, type: 'jpeg', quality: 92 });
      await p.close();
    }
  } else if (mode === 'preview') {
    const p = await open(b, 1080, 1920);
    for (const t of process.argv.slice(3).map(Number)) {
      await p.evaluate(x => window.renderFrame(x), t);
      await p.screenshot({ path: `prev_${String(t).replace('.', '_')}.png` });
    }
  } else {
    const workers = 6, per = Math.ceil(TOTAL / workers);
    const part = process.argv[3] !== undefined ? [Number(process.argv[3])] : [...Array(workers).keys()];
    await Promise.all(part.map(async w => {
      const p = await open(b, 1080, 1920);
      for (let i = w * per; i < Math.min(TOTAL, (w + 1) * per); i++) {
        if (fs.existsSync('frames/' + String(i).padStart(4, '0') + '.png')) continue;
        await p.evaluate(t => window.renderFrame(t), i / FPS);
        await p.screenshot({ path: 'frames/' + String(i).padStart(4, '0') + '.png' });
      }
    }));
  }
  await b.close();
})();

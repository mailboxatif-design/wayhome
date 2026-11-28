// Screenshot the dashboard logged in as the demo family. Usage: node shot.js <out.png> [width] [height]
const fs = require('fs');
const path = require('path');
const puppeteer = require('C:/Users/Atif Khan/task-alert-app/node_modules/puppeteer-core');
(async () => {
  const token = fs.readFileSync(path.join(__dirname, '.demo_token'), 'utf8').trim();
  const [out, w = 1600, h = 960] = process.argv.slice(2);
  const b = await puppeteer.launch({ executablePath: 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true });
  const p = await b.newPage();
  const errors = [];
  p.on('pageerror', (e) => errors.push(e.message));
  p.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  await p.setViewport({ width: +w, height: +h, isMobile: +w < 600, hasTouch: +w < 600 });
  await p.goto('http://127.0.0.1:8000/', { waitUntil: 'networkidle2' });
  await p.evaluate((t) => localStorage.setItem('wh_token', t), token);
  await p.goto('http://127.0.0.1:8000/', { waitUntil: 'networkidle2' });
  await new Promise((r) => setTimeout(r, 3500));
  await p.screenshot({ path: out });
  console.log(errors.length ? 'JS errors:\n' + errors.join('\n') : 'no JS errors');
  await b.close();
})();

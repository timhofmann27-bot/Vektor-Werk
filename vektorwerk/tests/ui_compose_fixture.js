// Erzeugt tests/fixtures/ui_compose.json: Sticker/Aufnäher/Button, wie die Oberfläche sie berechnet.
// test_product.py vergleicht app/product.py damit. Neu erzeugen nach Änderungen an compose() in index.html:
//   PLAYWRIGHT=/pfad/zu/node_modules/playwright VW_URL=http://127.0.0.1:8766 node tests/ui_compose_fixture.js
const { chromium } = require(process.env.PLAYWRIGHT || 'playwright');
const fs = require('fs'), path = require('path');
const URL = process.env.VW_URL || 'http://127.0.0.1:8766';
const IMG = path.join(__dirname, '..', '..', 'docs', 'logo.png');
const CASES = [
  ['sticker', { profile: 'wmd', shape: 'contour', w: 80, lock: 'w' }],
  ['sticker', { profile: 'wmd', shape: 'rect', w: 105, h: 105 }],
  ['sticker', { profile: 'wmd', shape: 'contour', w: 60, h: 60, lock: 'h' }],
  ['sticker', { profile: 'cut', shape: 'circle', w: 50, h: 50 }],
  ['sticker', { profile: 'cut', shape: 'oval', w: 100, h: 60 }],
  ['sticker', { profile: 'roland', shape: 'rounded', w: 85, h: 55, radius: 4, transparent: true }],
  ['sticker', { profile: 'wmd', shape: 'contour', w: 80, transparent: true }],
  ['sticker', { profile: null, shape: 'circle', w: 0 }],
  ['patch', { shape: 'contour', w: 80 }],
  ['patch', { shape: 'rounded', w: 90, h: 60 }],
  ['button', { d: 38, cut: 47 }],
  ['button', { d: 56, cut: 67 }],
];
(async () => {
  const b = await chromium.launch(); const page = await b.newPage();
  await page.goto(URL); await page.waitForTimeout(600);
  await page.evaluate(() => { $('#tourDlg').close(); });
  await page.setInputFiles('#pick', IMG);
  await page.waitForFunction(() => document.body.classList.contains('has-result'), null, { timeout: 60000 });
  const out = await page.evaluate(CASES => {
    const f = cur(), svg = editedSvg(f), width_cm = +f.settings.width_cm, res = [];
    for (const [type, over] of CASES) {
      const base = productDefaults(type, f), p = { ...base, ...over };
      if (type === 'sticker' && over.profile !== undefined && over.profile !== null) {
        const pr = PRINT_PROFILES.find(x => x.id === over.profile);
        Object.assign(p, { cutName: pr.cut, cutContour: pr.cutContour, whiteName: pr.white, gap: pr.gap, bleed: pr.bleed });
        if (pr.cutContour === undefined) delete p.cutContour;
      }
      if (over.profile === null) { delete p.profile; delete p.cutContour; }
      f.product = p; f._pc = null;
      const c = compose(f), info = formatInfo(f);
      res.push({ product: JSON.parse(JSON.stringify(p)), endMm: c.endMm, dataMm: c.dataMm, motifMm: c.motifMm, cb: c.cb.map(v => v / c.u),
                 vb: c.vb.map(v => v / c.u), u: c.u, cutName: c.cutName, whiteName: c.whiteName, hasCut: c.hasCut,
                 warns: info.warns, rows: info.rows });
    }
    f.product = null; f._pc = null;
    return { svg, width_cm, cases: res };
  }, CASES);
  fs.writeFileSync(path.join(__dirname, 'fixtures', 'ui_compose.json'), JSON.stringify(out, null, 1));
  console.log('Fälle:', out.cases.length, 'SVG', out.svg.length, 'Zeichen');
  await b.close();
})();

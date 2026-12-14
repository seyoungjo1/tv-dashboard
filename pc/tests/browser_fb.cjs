// 직원 업로드 HTML · 공지 HTML 의 인터넷(Firebase) 보내기 — 실제 크로미움에서 연다. 가짜 Firebase 는 Python 쪽에서 띄운다.
//   node browser_fb.cjs <uploader.html> <notice.html> <password> <json-file>
let pw;
try { pw = require('playwright-core'); } catch (_) { pw = require('playwright'); }
const [html, notice, password, jsonFile] = process.argv.slice(2);
(async () => {
  const b = await pw.chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {});
  const logs = [];
  const page = async (url) => {
    const p = await b.newPage();
    p.on('console', m => logs.push(m.type() + ': ' + m.text()));
    p.on('pageerror', e => logs.push('pageerror: ' + e.message));
    await p.goto('file://' + url);
    return p;
  };
  // 1) 폴더 업로드 도구: JSON 파일 올리기 → TV(가짜)가 받아 결과
  const p = await page(html);
  await p.fill('#pw', password);
  await p.setInputFiles('#pick', jsonFile);
  await p.click('#send');
  await p.waitForFunction(() => /완료!|올리지 못했습니다|거절|오류|응답이 없습니다/.test(document.querySelector('#msg').textContent), null, { timeout: 90000 });
  const msg = await p.locator('#msg').innerText();
  // 2) 공지 도구: 불러오기 → 한 줄 바꿔 저장
  const n = await page(notice);
  await n.fill('#pw', password);
  await n.click('#unlockBtn');
  await n.waitForFunction(() => /불러왔습니다|아직 공지가 없습니다|불러오지 못했습니다/.test(document.querySelector('#msg').textContent), null, { timeout: 90000 });
  const loaded = await n.locator('#msg').innerText();
  await n.locator('#items input').first().fill('Firebase 공지 시험');
  await n.click('#saveBtn');
  await n.waitForFunction(() => /저장했습니다|저장하지 못했습니다/.test(document.querySelector('#msg').textContent), null, { timeout: 90000 });
  const nmsg = await n.locator('#msg').innerText();
  console.log(JSON.stringify({ msg, loaded, nmsg, logs: logs.slice(0, 30) }));
  await b.close();
})().catch(e => { console.log(JSON.stringify({ error: String(e && e.stack || e), logs: [] })); process.exit(1); });

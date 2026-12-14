// PC 화면(ui.html)을 실제 크로미움으로: PC 프로그램 응답은 가짜(route). 사용: node browser_ui.cjs <ui.html>
let pw; try { pw = require('playwright-core'); } catch (e) { pw = require('playwright'); }
const fs = require('fs');
(async () => {
  const html = fs.readFileSync(process.argv[2], 'utf8');
  const b = await pw.chromium.launch(); const p = await b.newPage({ viewport: { width: 1600, height: 900 } });
  const sent = [], logs = [];
  p.on('pageerror', e => logs.push('pageerror ' + e.message));
  p.on('dialog', d => { logs.push('dialog ' + d.message().split('\n')[0]); d.accept(); });
  const tree = [{p:'SHE팀',d:true,t:1},{p:'SHE팀/index.html',s:100,t:1,h:'d'},{p:'SHE팀/a.png',s:500000,t:1,h:'a'},{p:'SHE팀/b.png',s:400000,t:1,h:'b'},{p:'SHE팀/c.json',s:100,t:1,h:'c'},
                {p:'생산팀',d:true,t:1},{p:'생산팀/index.html',s:100,t:1,h:'e'}];
  const state = { tree, menu:{items:[{folder:'SHE팀',title:'SHE팀',index:'index.html'},{folder:'생산팀',title:'생산팀',index:'index.html'}]},
                  status:{versionName:'1.12.1'}, settings:{}, caps:['get-lane','firebase','thumb'], relay:{} };
  await p.route('**/*', async (r) => {
    const u = new URL(r.request().url());
    if (u.pathname === '/') return r.fulfill({ contentType: 'text/html', body: html });
    if (u.pathname === '/api/info') return r.fulfill({ json: { version:'1.12.1', disk_version:'1.12.1', configured:true, repo:'x/y', tv:'osan1', tvs:['osan1'], mode:'auto', cfgPath:'c', root:'r' } });
    if (u.pathname === '/api/state') return r.fulfill({ json: state });
    if (u.pathname === '/api/preview') return r.fulfill({ json: { ready: true } });
    if (u.pathname === '/api/tvs') return r.fulfill({ json: { items: [], current: 'osan1' } });
    if (u.pathname === '/api/send') { sent.push(r.request().postDataJSON()); return r.fulfill({ json: { id: '1-a' } }); }
    if (u.pathname.startsWith('/api/')) return r.fulfill({ json: {} });
    if (u.pathname.startsWith('/preview/')) return r.fulfill({ contentType: 'text/html', body: '<h1>x</h1>' });
    return r.fulfill({ status: 404, body: '' });
  });
  await p.goto('http://pc.test/'); await p.waitForTimeout(1500);
  const src = async () => decodeURIComponent((await p.getAttribute('#tvContent iframe', 'src').catch(() => null)) || '');
  const before = await src();
  await p.click('#tvSide [data-tvf="생산팀"]'); await p.waitForTimeout(800);
  const after = await src();
  const node = (path) => p.locator(`#treeBody .node[data-p="${path}"]`);
  await node('SHE팀').click(); await p.waitForTimeout(300);
  await node('SHE팀/index.html').click(); await p.waitForTimeout(300);
  await node('SHE팀/a.png').click({ modifiers: ['Control'] });
  await node('SHE팀/c.json').click({ modifiers: ['Shift'] });
  await p.waitForTimeout(200);
  const picked = await p.$$eval('#treeBody .node.pick', ns => ns.map(n => n.dataset.p));
  await p.keyboard.press('Delete'); await p.waitForTimeout(800);
  console.log(JSON.stringify({ before, after, picked, sent, logs }));
  await b.close();
})();

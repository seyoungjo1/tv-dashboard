// Firebase 중계 (직원 업로드 도구 · 공지 도구 공통, 1.12.0~) — PC tvrelay/firebase.py · TV FireStore.kt 와 같은 규격 (docs/firebase-relay.md)
//  Firestore b/<상자>/o/<id> 조각 · c/<id> 묶음 · r/<이름표> · Realtime b/<상자>/v/<tv>/<줄> 종
//  상자는 이 도구 전용 (폴더 키에서 만든 것) — 관리자 상자에는 손댈 수 없다.
function makeFbRelay(fb, box) {
  const enc = new TextEncoder();
  const LS = 'tvtool.fb.' + fb.project;
  let tok = '', exp = 0;
  const now = () => Date.now();
  const hex = (n) => [...crypto.getRandomValues(new Uint8Array(n))].map(b => b.toString(16).padStart(2, '0')).join('');
  const newId = () => 'F-' + hex(16);
  const rid = (branch) => branch.replace(/\//g, '~');
  const b64 = (u8) => { let s = ''; for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000)); return btoa(s); };
  const unb64 = (s) => Uint8Array.from(atob(s), c => c.charCodeAt(0));
  const root = `projects/${fb.project}/databases/(default)/documents`;

  async function token(force) {
    if (!force && tok && now() < exp - 120000) return tok;
    const saved = localStorage.getItem(LS) || '';
    if (saved) {
      const r = await fetch(`${fb.token}/v1/token?key=${fb.key}`, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: 'grant_type=refresh_token&refresh_token=' + encodeURIComponent(saved) });
      if (r.ok) { const d = await r.json(); tok = d.id_token; exp = now() + (+d.expires_in || 3600) * 1000; localStorage.setItem(LS, d.refresh_token || saved); return tok; }
      localStorage.removeItem(LS);
    }
    const r = await fetch(`${fb.auth}/v1/accounts:signUp?key=${fb.key}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"returnSecureToken":true}' });
    if (!r.ok) throw new Error('Firebase 로그인 실패 (' + r.status + ') — 관리자에게 알려 주세요');
    const d = await r.json();
    tok = d.idToken; exp = now() + (+d.expiresIn || 3600) * 1000; localStorage.setItem(LS, d.refreshToken);
    return tok;
  }

  async function fs(method, path, body, okCodes) {
    okCodes = okCodes || [200];
    let force = false, wait = 1000;
    for (let a = 0; a < 4; a++) {
      let r;
      try {
        r = await fetch(`${fb.fs}/v1/${root}${path}`, { method, cache: 'no-store',
          headers: { 'Authorization': 'Bearer ' + await token(force), ...(body ? { 'Content-Type': 'application/json' } : {}) },
          body: body ? JSON.stringify(body) : undefined });
      } catch (e) { if (a === 3) throw new Error('인터넷 연결을 확인하세요 (' + e.message + ')'); await new Promise(x => setTimeout(x, wait)); wait *= 2; continue; }
      force = false;
      if (okCodes.includes(r.status)) { const t = await r.text(); return { status: r.status, body: t ? JSON.parse(t) : null }; }
      if (r.status === 401 && a < 3) { force = true; continue; }
      if ([429, 500, 502, 503, 504].includes(r.status) && a < 3) { await new Promise(x => setTimeout(x, wait)); wait *= 2; continue; }
      let m = ''; try { m = JSON.stringify((await r.json()).error || '').slice(0, 160); } catch (_) {}
      throw new Error(`Firebase 오류 ${r.status} ${m}`);
    }
    throw new Error('Firebase 응답 없음');
  }

  async function db(method, path, body) {
    const q = 'auth=' + encodeURIComponent(await token()) + (fb.ns ? '&ns=' + fb.ns : '');
    const r = await fetch(`${fb.db}/b/${box}/${path}.json?${q}`, { method, cache: 'no-store', body: body === undefined ? undefined : JSON.stringify(body) });
    if (!r.ok) throw new Error('Firebase(Realtime) 오류 ' + r.status);
    return r.json();
  }

  const doc = (coll, id) => `/b/${box}/${coll}/${id}`;
  const tvk = (tv) => tv.replace(/\./g, ',');
  const bump = (tv, lane) => db('PUT', `v/${tvk(tv)}/${lane}`, `${now()}-${hex(3)}`);

  // 작업 올리기: sealed = [[조각 이름, 암호화된 내용]] → 조각 → 묶음 → 이름표 relay/<tv>/up/<gid>/<id> → 종
  async function put(tv, gid, id, sealed, prog) {
    const files = {};
    let i = 0;
    for (const [name, data] of sealed) {
      const oid = newId();
      await fs('PATCH', doc('o', oid), { fields: { d: { bytesValue: b64(data) }, t: { integerValue: String(now()) } } });
      files[name] = { stringValue: oid };
      if (prog) prog(++i / sealed.length);
    }
    const cid = newId();
    await fs('PATCH', doc('c', cid), { fields: { f: { mapValue: { fields: files } }, t: { integerValue: String(now()) }, m: { stringValue: 'up' } } });
    const branch = `relay/${tv}/up/${gid}/${id}`;
    await fs('PATCH', doc('r', rid(branch)), { fields: { n: { stringValue: branch }, c: { stringValue: cid }, t: { integerValue: String(now()) } } });
    await bump(tv, 'up');
  }

  // 결과 기다리기: relay/<tv>/res/<id> 가 생기면 m(암호화된 결과)을 돌려주고 결과를 지운다. 없으면 null
  let lastVer = null;
  async function result(tv, id) {
    const v = (await db('GET', `v/${tvk(tv)}/res`)) || '0';
    if (v === lastVer) return null;                     // 종이 그대로 — Firestore 를 읽지 않는다
    const branch = `relay/${tv}/res/${id}`;
    const r = await fs('GET', doc('r', rid(branch)), null, [200, 404]);
    if (r.status !== 200) { lastVer = v; return null; }
    const cid = r.body.fields.c.stringValue;
    const c = await fs('GET', doc('c', cid));
    const files = c.body.fields.f.mapValue.fields;
    const m = await fs('GET', doc('o', files.m.stringValue));
    const sealed = unb64(m.body.fields.d.bytesValue);
    const names = Object.values(files).map(x => `${root}${doc('o', x.stringValue)}`);
    await fs('POST', ':commit', { writes: [{ delete: `${root}${doc('r', rid(branch))}` }, { delete: `${root}${doc('c', cid)}` }, ...names.map(n => ({ delete: n }))] });
    await bump(tv, 'res');
    return sealed;
  }

  return { put, result };
}

# -*- coding: utf-8 -*-
"""DPS 제품 사진 주소 → CSV

원가분석(cost-analyzer)의 [제품 사진 → DPS에서 바로 가져오기]와 같은 조회를 PC 에서 돌려
SKU · 제품명 · 사진주소를 CSV(엑셀에서 바로 열리는 UTF-8 BOM)로 저장한다.

  조회:  POST http://dps.daesang.com/product/prdtInfoTabView.do  (원가분석 12-dbmgr.js 와 같은 파라미터)
  응답:  {"totalcount":N, "list":[{"SKU":..., "RPST_IMG":"/upload/prdt/img/...", ...}, ...]}
  사진주소: RPST_IMG 가 상대경로면 http://dps.daesang.com 을 붙인다(원가분석 parseProdImg 와 같음).
           사진이 없는 SKU 는 넣지 않는다(원가분석과 같음).

쓰는 법 (dps_photos.bat 더블클릭이면 전부 물어본다)
  1) 바로 조회: 로그인이 필요하면 DPS 아이디·비밀번호를 묻고, 로그인 화면의 <form> 을 읽어
     아이디·비밀번호 칸을 채워 로그인한 뒤 같은 세션으로 조회한다. 비밀번호는 저장하지 않는다.
     자동 로그인이 안 되면 로그인 화면 구조를 진단해 출력한다(입력값은 출력하지 않음).
     다음 대안: 브라우저 쿠키(F12 → Network → Request Headers 의 Cookie 값) 붙여넣기.
  2) 쿠키가 번거로우면: 브라우저 콘솔 명령을 클립보드에 복사해 준다 →
     DPS 화면 F12 → Console → 붙여넣기 → Enter → CSV 가 바로 내려받아진다.
  3) 이미 저장해 둔 DPS 응답(텍스트/JSON)이나 원가분석 폴더의 product_images.json 이 있으면 그 파일을 bat 에 끌어다 놓으면 CSV 로 바꾼다.

표준 라이브러리만 쓴다.
"""
import csv
import datetime as dt
import getpass
import html.parser
import http.cookiejar
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request

DOM = 'http://dps.daesang.com'
URL = DOM + '/product/prdtInfoTabView.do'
# 원가분석 12-dbmgr.js _DPS_PARAMS 와 같은 값 (pageNum 만 바꿔 가며 쪽 넘김)
PARAMS = ('tabNm=ALL&menuOpenCss=&dtlSku=&scroll=&total_prdsch=&cate1=&cate2=&cate3='
          '&start_year=&start_month=&end_year=&end_month=&pageNum=1&mate_nm=&sku=&barcode='
          '&search_pm=&manufaturer=&itemnumber=&main_comp=&food_type=&sortOut=sort_cnt'
          '&rowCount=10000&back_flag=N')
NAME_KEYS = ('PRDT_NM', 'PRDT_NAME', 'PRD_NM', 'PROD_NM', 'GOODS_NM', 'ITEM_NM', 'SKU_NM')


def full_url(p):
    p = str(p or '').strip()
    if not p:
        return ''
    if re.match(r'^https?:', p, re.I):
        return p
    return DOM + urllib.parse.quote(p, safe='/%:?&=#+@;,')  # JS encodeURI 와 같은 범위


def name_of(it):
    for k in NAME_KEYS:
        v = str(it.get(k) or '').strip()
        if v:
            return v
    for k, v in it.items():  # 모르는 이름이면 PRDT…NM 비슷한 칸
        if 'PRDT' in k.upper() and k.upper().endswith('NM') and str(v or '').strip():
            return str(v).strip()
    return ''


def rows_from_list(items):
    out = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        sku = re.sub(r'\s', '', str(it.get('SKU') or ''))
        url = full_url(it.get('RPST_IMG'))
        if sku and url:
            out[sku] = (sku, name_of(it), url)
    return out


def rows_from_text(t):
    """저장해 둔 DPS 응답(JSON 이든 화면 복붙이든) → 행. 원가분석 parseProdImg 의 DPS 원본 인식과 같은 방식."""
    t = t.lstrip('\ufeff').strip()
    try:
        j = json.loads(t)
        if isinstance(j, dict) and 'list' not in j:  # 원가분석 product_images.json {SKU: 주소}
            r = {re.sub(r'\s', '', k): (re.sub(r'\s', '', k), '', full_url(v))
                 for k, v in j.items() if isinstance(v, str) and v.strip() and k.strip()}
            if r:
                return r
        items = j.get('list') if isinstance(j, dict) else j
        if isinstance(items, list):
            r = rows_from_list(items)
            if r:
                return r
    except ValueError:
        pass
    out = {}
    chunks = t.split('"SKU"')
    for ch in chunks[1:]:
        m = re.match(r'\s*:\s*"([^"]*)"', ch)
        if not m:
            continue
        sku = re.sub(r'\s', '', m[1])
        im = re.search(r'"RPST_IMG"\s*:\s*"([^"]*)"', ch)
        nm = re.search(r'"(?:%s)"\s*:\s*"([^"]*)"' % '|'.join(NAME_KEYS), ch)
        url = full_url(im[1] if im else '')
        if sku and url:
            out[sku] = (sku, nm[1].strip() if nm else '', url)
    return out


UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0 Safari/537.36')


class NeedLogin(RuntimeError):
    pass


class Session:
    """쿠키를 기억하는 연결 하나 (로그인 → 조회까지 같은 세션)."""

    def __init__(self, cookie=''):
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.cookie = cookie

    def open(self, url, data=None, headers=None):
        h = {'User-Agent': UA, 'Accept-Language': 'ko-KR,ko;q=0.9'}
        h.update(headers or {})
        if self.cookie:
            h['Cookie'] = self.cookie
        if isinstance(data, dict):
            data = urllib.parse.urlencode(data).encode()
        req = urllib.request.Request(url, data=data, headers=h, method='POST' if data is not None else 'GET')
        with self.op.open(req, timeout=120) as r:
            return r.geturl(), r.read().decode(r.headers.get_content_charset() or 'utf-8', 'replace')


def fetch(sess):
    hdr = {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
           'X-Requested-With': 'XMLHttpRequest',
           'Accept': 'application/json, text/javascript, */*; q=0.01',
           'Origin': DOM,
           'Referer': DOM + '/product/prdtInfoTabView.do'}
    rows, page, total = {}, 1, None
    while True:
        body = re.sub(r'pageNum=\d+', 'pageNum=%d' % page, PARAMS).encode()
        url, txt = sess.open(URL, data=body, headers=hdr)
        try:
            j = json.loads(txt)
        except ValueError:
            snip = re.sub(r'\s+', ' ', txt[:200])
            low = (url + txt).lower()
            if 'password' in low or 'login' in low or '로그인' in txt:
                raise NeedLogin('로그인 화면이 돌아왔습니다 — 앞부분: ' + snip)
            raise RuntimeError('JSON 이 아닌 응답 — 앞부분: ' + snip)
        items = j.get('list') or []
        if total is None:
            try:
                total = int(j.get('totalcount'))
            except (TypeError, ValueError):
                total = 0
        before = len(rows)
        rows.update(rows_from_list(items))
        print('  %d쪽: %d개 받음 (사진 있는 SKU 누적 %d)' % (page, len(items), len(rows)))
        if not items or page * 10000 >= total or (len(rows) == before and page > 1) or page >= 50:
            break
        page += 1
    return rows, total


# ── 로그인: 로그인 화면의 <form> 을 읽어 아이디·비밀번호 칸을 찾아 채운다 ──
class _Forms(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms, self.cur, self.loose, self.scripts, self._in_script = [], None, [], [], False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or '') for k, v in attrs}
        if tag == 'form':
            self.cur = {'action': a.get('action', ''), 'method': a.get('method', 'get').lower(),
                        'id': a.get('id', '') or a.get('name', ''), 'inputs': []}
            self.forms.append(self.cur)
        elif tag == 'input':
            item = {'name': a.get('name', ''), 'id': a.get('id', ''),
                    'type': (a.get('type') or 'text').lower(), 'value': a.get('value', '')}
            (self.cur['inputs'] if self.cur is not None else self.loose).append(item)
        elif tag == 'script':
            self._in_script = True

    def handle_endtag(self, tag):
        if tag == 'form':
            self.cur = None
        elif tag == 'script':
            self._in_script = False

    def handle_data(self, d):
        if self._in_script:
            self.scripts.append(d)


LOGIN_URL_RE = re.compile(r"""["']([^"'\s]*log_?in[^"'\s]*)["']""", re.I)
JS_REDIRECT_RE = re.compile(r"""location(?:\.href)?\s*(?:=|\.replace\()\s*["']([^"']+)["']""")


def _parse(page):
    f = _Forms()
    try:
        f.feed(page)
    except Exception:
        pass
    if f.loose:  # <form> 밖에 있는 입력칸(자바스크립트로 보내는 화면)
        f.forms.append({'action': '', 'method': 'post', 'id': '(form 없음)', 'inputs': f.loose})
    js = '\n'.join(f.scripts)
    urls = []
    for m in LOGIN_URL_RE.finditer(js):
        u = m.group(1)
        if ('/' in u or '.do' in u or '.jsp' in u) and u not in urls:
            urls.append(u)
    return f.forms, urls, js


def _has_pw(forms):
    return [f for f in forms if any(i['type'] == 'password' for i in f['inputs'])]


def find_login_page(sess):
    tried = []
    for path in ('/main.do', '/', '/login.do', '/login/login.do', '/login/loginForm.do',
                 '/loginForm.do', '/user/login.do', '/member/login.do'):
        try:
            url, page = sess.open(DOM + path)
        except Exception as e:
            tried.append('%s (%s)' % (path, e))
            continue
        # 자바스크립트로만 넘기는 화면이면 한 번 따라간다
        m = JS_REDIRECT_RE.search(page)
        if not _has_pw(_parse(page)[0]) and m and len(page) < 5000:
            try:
                url, page = sess.open(urllib.parse.urljoin(url, m.group(1)))
            except Exception:
                pass
        forms, urls, js = _parse(page)
        if _has_pw(forms):
            return url, page, forms, urls, js
        tried.append('%s → %s (비밀번호 칸 없음)' % (path, url))
    raise RuntimeError('로그인 화면을 찾지 못했습니다: ' + '; '.join(tried))


def login(sess, uid, pw):
    url, page, forms, urls, js = find_login_page(sess)
    form = _has_pw(forms)[0]
    ins = form['inputs']
    pw_i = next(i for i in ins if i['type'] == 'password')
    k = ins.index(pw_i)
    cand = [i for i in ins[:k] if i['type'] in ('text', 'email', 'tel', 'number') and (i['name'] or i['id'])]
    if not cand:
        cand = [i for i in ins if re.search(r'id|user|emp|sabun|login', i['name'] + i['id'], re.I)
                and i['type'] not in ('password', 'hidden', 'checkbox', 'submit', 'button')]
    if not cand:
        raise RuntimeError('아이디 칸을 찾지 못했습니다')
    id_i = cand[-1]
    data = {}
    for i in ins:
        if i['name'] and i['type'] == 'hidden':
            data[i['name']] = i['value']
    data[id_i['name'] or id_i['id']] = uid
    data[pw_i['name'] or pw_i['id']] = pw
    act = form['action'].strip()
    if not act or act.startswith('#') or act.lower().startswith('javascript'):
        act = urls[0] if urls else url
    target = urllib.parse.urljoin(url, act)
    print('  로그인 화면: %s' % url)
    print('  보내는 곳 : %s  (아이디칸 %s, 비밀번호칸 %s, 숨은칸 %d개)'
          % (target, id_i['name'] or id_i['id'], pw_i['name'] or pw_i['id'],
             sum(1 for i in ins if i['type'] == 'hidden' and i['name'])))
    if re.search(r'rsa|encrypt|crypto|sha256', js, re.I):
        print('  참고: 로그인 화면 스크립트에 암호화(RSA/encrypt 등) 흔적이 있습니다 — 실패하면 아래 진단을 보내 주세요.')
    sess.open(target, data=data, headers={'Content-Type': 'application/x-www-form-urlencoded',
                                          'Origin': DOM, 'Referer': url})


def diagnose():
    """자동 로그인이 안 될 때 로그인 화면 구조를 보여 준다(입력값·비밀번호는 출력하지 않음)."""
    print('\n── 로그인 화면 진단 (이 부분을 복사해 보내 주세요) ──')
    try:
        url, page, forms, urls, js = find_login_page(Session())
    except Exception as e:
        print('  ' + str(e))
        return
    print('  주소: ' + url)
    for f in forms:
        print('  form[%s] method=%s action=%r' % (f['id'], f['method'], f['action']))
        for i in f['inputs']:
            print('     input name=%r id=%r type=%s' % (i['name'], i['id'], i['type']))
    print('  스크립트 속 로그인 주소: %s' % (', '.join(urls) or '없음'))
    flags = [w for w in ('RSA', 'encrypt', 'crypto', 'SHA256', 'base64', 'ajax', 'sso', 'captcha')
             if re.search(w, js, re.I)]
    print('  스크립트 키워드: %s' % (', '.join(flags) or '없음'))
    for m in list(re.finditer(r'function\s+\w*[Ll]ogin\w*\s*\([^)]*\)\s*\{', js))[:2]:
        print('  ' + re.sub(r'\s+', ' ', js[m.start():m.start() + 600]))
    print('──────────────────────────────────────────────')


def save(rows, path):
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['SKU', '제품명', '사진주소'])
        for k in sorted(rows):
            w.writerow(rows[k])
    return path


# 브라우저 콘솔용 — DPS 화면에서 실행하면 CSV 가 바로 내려받아진다(로그인 세션을 그대로 씀).
# clip 으로 복사할 때 깨지지 않게 ASCII 만 쓴다(한글은 \u 이스케이프).
SNIPPET = r"""(async()=>{
const r=await fetch('/product/prdtInfoTabView.do',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded; charset=UTF-8','X-Requested-With':'XMLHttpRequest'},body:'%s'});
const j=await r.json();const NK=%s;const m={};
for(const it of (j.list||[])){const s=String(it.SKU||'').replace(/\s/g,'');let p=String(it.RPST_IMG||'').trim();if(!s||!p)continue;
p=/^https?:/i.test(p)?p:'http://dps.daesang.com'+encodeURI(p);let n='';for(const k of NK){if(it[k]){n=String(it[k]).trim();break;}}m[s]=[s,n,p];}
const q=v=>'"'+String(v).replace(/"/g,'""')+'"';
const lines=['SKU,\uC81C\uD488\uBA85,\uC0AC\uC9C4\uC8FC\uC18C'].concat(Object.keys(m).sort().map(k=>m[k].map(q).join(',')));
const b=new Blob(['\uFEFF'+lines.join('\r\n')],{type:'text/csv'});const a=document.createElement('a');
const d=new Date();a.download='dps_photos_'+d.getFullYear()+String(d.getMonth()+1).padStart(2,'0')+String(d.getDate()).padStart(2,'0')+'.csv';
a.href=URL.createObjectURL(b);document.body.appendChild(a);a.click();a.remove();
console.log('DPS photos: '+Object.keys(m).length+' / total '+j.totalcount+' -> '+a.download);
})();""" % (PARAMS, json.dumps(list(NAME_KEYS)))


def to_clipboard(s):
    if os.name != 'nt':
        return False
    try:
        subprocess.run('clip', input=s.encode('ascii'), check=True, shell=True)
        return True
    except Exception:
        return False


def out_path():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, 'dps_photos_%s.csv' % dt.date.today().strftime('%Y%m%d'))


def convert_files(paths):
    for p in paths:
        with open(p, 'rb') as f:
            raw = f.read()
        for enc in ('utf-8-sig', 'cp949'):
            try:
                txt = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            txt = raw.decode('utf-8', 'replace')
        rows = rows_from_text(txt)
        if not rows:
            print('[%s] SKU·RPST_IMG 짝을 찾지 못했습니다 — DPS 조회 응답이 맞는지 확인하세요.' % p)
            continue
        dst = os.path.splitext(p)[0] + '_photos.csv'
        save(rows, dst)
        print('[%s] 사진 있는 SKU %d개 → %s' % (p, len(rows), dst))


def run(sess, label):
    print('조회 중 (%s)…' % label)
    rows, total = fetch(sess)
    if not rows:
        raise RuntimeError('사진 있는 SKU 가 0개입니다 (전체 %s개)' % total)
    dst = save(rows, out_path())
    print()
    print('완료: 전체 %s개 중 사진 있는 SKU %d개 → %s' % (total, len(rows), dst))


def main():
    files = [a for a in sys.argv[1:] if os.path.isfile(a)]
    if files:
        convert_files(files)
        return
    print('DPS 제품 사진 주소 → CSV')
    print('=' * 50)
    sess = Session()
    try:
        return run(sess, '로그인 없이')
    except Exception as e:
        print('  ' + str(e))

    # 1) 아이디·비밀번호로 로그인 (비밀번호는 화면에 안 보이고 저장하지 않음)
    print()
    print('DPS 로그인이 필요합니다.')
    uid = input('DPS 아이디 (Enter = 건너뜀): ').strip()
    if uid:
        pw = getpass.getpass('비밀번호 (입력해도 화면에 안 보임): ')
        try:
            login(sess, uid, pw)
            return run(sess, '로그인 후')
        except Exception as e:
            print('  실패: %s' % e)
            diagnose()

    # 2) 브라우저 쿠키
    print()
    print('브라우저에서 이미 로그인했다면 쿠키로도 됩니다.')
    print('  크롬 DPS 화면 → F12 → Network → 아무 요청 클릭 → Request Headers 의 "Cookie:" 값을 통째로 복사.')
    c = input('Cookie (Enter = 건너뜀): ').strip()
    if c:
        if c.lower().startswith('cookie:'):
            c = c[7:].strip()
        try:
            return run(Session(c if '=' in c else 'JSESSIONID=' + c), '쿠키로')
        except Exception as e:
            print('  실패: %s' % e)

    # 3) 브라우저 콘솔에서 바로 CSV 내려받기
    print()
    print('대신 브라우저에서 바로 받기:')
    if to_clipboard(SNIPPET):
        print('  콘솔 명령을 클립보드에 복사했습니다.')
    else:
        print('  아래 명령을 복사하세요:\n')
        print(SNIPPET)
        print()
    print('  DPS 화면(로그인 상태) → F12 → Console → 붙여넣기 → Enter')
    print('  → dps_photos_YYYYMMDD.csv 가 내려받기 폴더에 저장됩니다.')
    print('  (콘솔이 붙여넣기를 막으면 "allow pasting" 을 한 번 입력한 뒤 다시 붙여넣기)')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass

# -*- coding: utf-8 -*-
"""DPS 제품 사진 주소 → CSV

원가분석(cost-analyzer)의 [제품 사진 → DPS에서 바로 가져오기]와 같은 조회를 PC 에서 돌려
SKU · 제품명 · 사진주소를 CSV(엑셀에서 바로 열리는 UTF-8 BOM)로 저장한다.

  조회:  POST http://dps.daesang.com/product/prdtInfoTabView.do  (원가분석 12-dbmgr.js 와 같은 파라미터)
  응답:  {"totalcount":N, "list":[{"SKU":..., "RPST_IMG":"/upload/prdt/img/...", ...}, ...]}
  사진주소: RPST_IMG 가 상대경로면 http://dps.daesang.com 을 붙인다(원가분석 parseProdImg 와 같음).
           사진이 없는 SKU 는 넣지 않는다(원가분석과 같음).

쓰는 법 (dps_photos.bat 더블클릭이면 전부 물어본다)
  1) 바로 조회: DPS 로그인이 필요하면 쿠키를 묻는다.
     크롬에서 DPS 로그인 → F12 → Network → 아무 요청 → Request Headers 의 Cookie 값 통째로 복사.
     (값만 넣으면 JSESSIONID 로 본다.) 쿠키는 저장하지 않는다.
  2) 쿠키가 번거로우면: 브라우저 콘솔 명령을 클립보드에 복사해 준다 →
     DPS 화면 F12 → Console → 붙여넣기 → Enter → CSV 가 바로 내려받아진다.
  3) 이미 저장해 둔 DPS 응답(텍스트/JSON)이나 원가분석 폴더의 product_images.json 이 있으면 그 파일을 bat 에 끌어다 놓으면 CSV 로 바꾼다.

표준 라이브러리만 쓴다.
"""
import csv
import datetime as dt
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


def fetch(cookie):
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    hdr = {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
           'X-Requested-With': 'XMLHttpRequest',
           'Accept': 'application/json, text/javascript, */*; q=0.01',
           'Referer': DOM + '/product/prdtInfoTabView.do',
           'User-Agent': 'Mozilla/5.0'}
    if cookie:
        hdr['Cookie'] = cookie
    rows, page, total = {}, 1, None
    while True:
        body = re.sub(r'pageNum=\d+', 'pageNum=%d' % page, PARAMS).encode()
        req = urllib.request.Request(URL, data=body, headers=hdr, method='POST')
        with op.open(req, timeout=120) as r:
            raw = r.read()
            cs = r.headers.get_content_charset() or 'utf-8'
        txt = raw.decode(cs, 'replace')
        try:
            j = json.loads(txt)
        except ValueError:
            low = txt.lower()
            why = '로그인 화면이 돌아왔습니다(쿠키 필요/만료)' if ('login' in low or '로그인' in txt) else 'JSON 이 아닌 응답'
            raise RuntimeError('%s — 앞부분: %s' % (why, re.sub(r'\s+', ' ', txt[:200])))
        items = j.get('list') or []
        if total is None:
            try:
                total = int(j.get('totalcount'))
            except (TypeError, ValueError):
                total = 0
        before = len(rows)
        rows.update(rows_from_list(items))
        print('  %d쪽: %d개 받음 (사진 있는 SKU 누적 %d)' % (page, len(items), len(rows)))
        got = page * 10000
        if not items or got >= total or len(rows) == before and page > 1 or page >= 50:
            break
        page += 1
    return rows, total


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


def main():
    files = [a for a in sys.argv[1:] if os.path.isfile(a)]
    if files:
        convert_files(files)
        return
    print('DPS 제품 사진 주소 → CSV')
    print('=' * 50)
    cookie = ''
    for attempt in (1, 2):
        try:
            print('조회 중 (%s)…' % ('쿠키 없이' if not cookie else '쿠키로'))
            rows, total = fetch(cookie)
            if not rows:
                raise RuntimeError('사진 있는 SKU 가 0개입니다 (전체 %s개)' % total)
            dst = save(rows, out_path())
            print()
            print('완료: 전체 %s개 중 사진 있는 SKU %d개 → %s' % (total, len(rows), dst))
            return
        except Exception as e:
            print('  실패: %s' % e)
            if attempt == 2:
                break
            print()
            print('DPS 로그인 쿠키가 필요할 수 있습니다.')
            print('  크롬에서 dps.daesang.com 로그인 → F12 → Network → 아무 요청 클릭 →')
            print('  Request Headers 의 "Cookie:" 값을 통째로 복사해 붙여넣으세요 (Enter 만 누르면 건너뜀).')
            c = input('Cookie: ').strip()
            if not c:
                break
            if c.lower().startswith('cookie:'):
                c = c[7:].strip()
            cookie = c if '=' in c else 'JSESSIONID=' + c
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

"""DPS 제품 사진 목록 → CSV.

원가분석(cost-analyzer) 의 [제품 사진 → DPS에서 바로 가져오기] 와 같은 조회를 한다 (Cost-analyzer/src/js/12-dbmgr.js).
    조회:  http://dps.daesang.com/product/prdtInfoTabView.do  (같은 파라미터, rowCount=10000)
    응답:  {"totalcount": N, "list": [{"SKU": ..., "RPST_IMG": "/upload/prdt/img/...", ...}, ...]}
    사진주소: RPST_IMG 가 상대경로면 http://dps.daesang.com 을 붙인다. 사진 없는 SKU 는 넣지 않는다 (원가분석 parseProdImg 와 같음).

DPS 로 들어가는 길 (SSO 로그인 뒤 — sso.login)
    1. GET  조회 주소 (원가분석 openDpsQuery 와 같은 GET)                 → 목록이면 끝
    2. GET  http://dps.daesang.com/main.do → 글자로 적힌 전달 폼(숨은 칸만)·location·meta refresh 를 몇 번 따라가
            DPS 쪽 SSO 연결이 세션을 세우게 한 뒤 1 을 다시
    3. POST 조회 주소 (DPS 화면이 쓰는 것과 같은 POST — 비밀번호 없음)       → 목록이면 끝
    끝내 안 되면 응답 본문을 out/last_response.html 에 남기고 실패.
    DPS 자체 로그인 화면(비밀번호 칸)이 나와도 거기에 비밀번호를 넣지 않는다 — DPS 는 http 라서.
"""
from __future__ import annotations

import csv
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit

from .sso import (COMPANY_DOMAIN, _LOCATION, SsoError, Trace, _soup, follow_sso_handoff, form_fields, login,
                  make_session, request_chain)

DOM = "http://dps.daesang.com"
QUERY_URL = DOM + "/product/prdtInfoTabView.do"
MAIN_URL = DOM + "/main.do"
# 원가분석 12-dbmgr.js _DPS_PARAMS 와 같은 값
PARAMS = ("tabNm=ALL&menuOpenCss=&dtlSku=&scroll=&total_prdsch=&cate1=&cate2=&cate3="
          "&start_year=&start_month=&end_year=&end_month=&pageNum=1&mate_nm=&sku=&barcode="
          "&search_pm=&manufaturer=&itemnumber=&main_comp=&food_type=&sortOut=sort_cnt"
          "&rowCount=10000&back_flag=N")
NAME_KEYS = ("PRDT_NM", "PRDT_NAME", "PRD_NM", "PROD_NM", "GOODS_NM", "ITEM_NM", "SKU_NM")
CSV_HEADER = ["SKU", "사진주소", "제품명"]      # SKU·주소가 앞 두 칸 — 원가분석 제품 사진 칸(코드 링크 2열)과 같은 순서
JSON_HEADERS = {"Accept": "application/json, text/javascript, */*; q=0.01", "X-Requested-With": "XMLHttpRequest"}
AVOID = re.compile(r"(?i)(logout|logoff|signout|pwd|passw|chg|change)")


# ── 목록 읽기 ──
def full_url(p: Any) -> str:
    p = str(p or "").strip()
    if not p:
        return ""
    if re.match(r"(?i)^https?:", p):
        return p
    return DOM + quote(p, safe="/%:?&=#+@;,")          # JS encodeURI 와 같은 범위


def name_of(it: dict) -> str:
    for k in NAME_KEYS:
        v = str(it.get(k) or "").strip()
        if v:
            return v
    for k, v in it.items():
        if "PRDT" in k.upper() and k.upper().endswith("NM") and str(v or "").strip():
            return str(v).strip()
    return ""


def rows_from_list(items: list) -> dict[str, tuple[str, str, str]]:
    """→ {SKU: (SKU, 사진주소, 제품명)}"""
    out: dict[str, tuple[str, str, str]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        sku = re.sub(r"\s", "", str(it.get("SKU") or ""))
        url = full_url(it.get("RPST_IMG"))
        if sku and url:
            out[sku] = (sku, url, name_of(it))
    return out


def rows_from_text(t: str) -> dict[str, tuple[str, str, str]]:
    """저장해 둔 DPS 응답(JSON·화면 복붙) 또는 원가분석 product_images.json({SKU: 주소}) → 행."""
    t = t.lstrip("\ufeff").strip()
    try:
        j = json.loads(t)
    except ValueError:
        j = None
    if isinstance(j, dict) and isinstance(j.get("list"), list):
        return rows_from_list(j["list"])
    if isinstance(j, list):
        return rows_from_list(j)
    if isinstance(j, dict):
        r = {re.sub(r"\s", "", k): (re.sub(r"\s", "", k), full_url(v), "")
             for k, v in j.items() if isinstance(v, str) and v.strip() and k.strip()}
        if r:
            return r
    out: dict[str, tuple[str, str, str]] = {}
    for ch in t.split('"SKU"')[1:]:
        m = re.match(r'\s*:\s*"([^"]*)"', ch)
        if not m:
            continue
        sku = re.sub(r"\s", "", m.group(1))
        im = re.search(r'"RPST_IMG"\s*:\s*"([^"]*)"', ch)
        nm = re.search(r'"(?:%s)"\s*:\s*"([^"]*)"' % "|".join(NAME_KEYS), ch)
        url = full_url(im.group(1) if im else "")
        if sku and url:
            out[sku] = (sku, url, nm.group(1).strip() if nm else "")
    return out


@dataclass
class Listing:
    rows: dict[str, tuple[str, str, str]]
    total: int
    keys: list[str]          # 목록 한 줄의 칸 이름 (값은 뺌) — 제품명 칸이 무엇인지 확인용


def parse_response(r: Any) -> Listing | None:
    """조회 응답이 사진 목록이면 Listing, 아니면 None (로그인 화면 등)."""
    if r.status_code != 200:
        return None
    text = r.content.decode("utf-8", "replace").lstrip("\ufeff").strip()
    try:
        j = json.loads(text)
    except ValueError:
        j = None
    if isinstance(j, dict) and isinstance(j.get("list"), list):
        items = j["list"]
        try:
            total = int(j.get("totalcount"))
        except (TypeError, ValueError):
            total = len(items)
        first = next((it for it in items if isinstance(it, dict)), {})
        return Listing(rows_from_list(items), total, list(first.keys()))
    if '"SKU"' in text and "RPST_IMG" in text:
        rows = rows_from_text(text)
        if rows:
            return Listing(rows, len(rows), [])
    return None


def looks_like_login(r: Any) -> bool:
    soup = _soup(r.content)
    if soup.select_one("#signin-form") is not None or soup.select_one("input[type=password]") is not None:
        return True
    return bool(re.search(r"(?i)(login|logon|sso)", r.url))


# ── DPS 세션 세우기 ──
def _company(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return host == COMPANY_DOMAIN or host.endswith("." + COMPANY_DOMAIN)


def next_hop(session: Any, trace: Trace, r: Any) -> Any:
    """글자로 적힌 다음 걸음 하나 — 숨은 칸만 있는 폼 · meta refresh · location. 없으면 None. JS 는 실행하지 않는다."""
    soup = _soup(r.content)
    for form in soup.select("form"):
        if form.get("id") == "signin-form" or form.select_one("input[type=password]") is not None:
            continue
        inputs = form.select("input[name]")
        if not inputs or any((e.get("type") or "text").lower() != "hidden" for e in inputs):
            continue
        action = urljoin(r.url, form.get("action") or r.url)
        if not _company(action) or AVOID.search(urlsplit(action).path):
            continue
        fields = form_fields(form)
        if (form.get("method") or "get").lower() == "post":
            return request_chain(session, trace, "POST", action, fields, r.url, plain_post_ok=True)
        return request_chain(session, trace, "GET", action + ("?" + urlencode(fields) if fields else ""), referer=r.url)
    targets = []
    for meta in soup.select("meta[http-equiv]"):
        if meta.get("http-equiv", "").lower() == "refresh":
            m = re.search(r"(?i)url\s*=\s*['\"]?([^'\";]+)", meta.get("content", ""))
            if m:
                targets.append(m.group(1).strip())
    src = "\n".join(sc.get_text() for sc in soup.select("script"))
    targets += [m.group(2).replace("\\/", "/") for m in _LOCATION.finditer(src)]
    for t in targets:
        if not t or "+" in t:
            continue
        url = urljoin(r.url, t)
        if _company(url) and not AVOID.search(urlsplit(url).path) and url != r.url:
            return request_chain(session, trace, "GET", url, referer=r.url)
    return None


def wake(session: Any, trace: Trace, notes: list[str]) -> None:
    """DPS 첫 화면을 열고 전달 폼·이동을 몇 걸음 따라간다 — DPS 의 SSO 연결이 세션 쿠키를 세우도록."""
    r = request_chain(session, trace, "GET", MAIN_URL)
    seen = {r.url}
    for _ in range(6):
        r2, handed = follow_sso_handoff(session, trace, r)
        if not handed:
            r2 = next_hop(session, trace, r)
        if r2 is None or r2.url in seen and not handed:
            break
        seen.add(r2.url)
        r = r2
    if looks_like_login(r):
        notes.append("DPS 첫 화면이 로그인 화면으로 끝남")


def fetch_list(session: Any, trace: Trace, echo: Callable[[str], None], notes: list[str]) -> tuple[Listing, bytes]:
    get_url = QUERY_URL + "?" + PARAMS

    def get(phase: str) -> tuple[Any, Listing | None]:
        trace.phase = phase
        r = request_chain(session, trace, "GET", get_url, referer=MAIN_URL, headers=JSON_HEADERS)
        return r, parse_response(r)

    echo("DPS 1/3 사진 목록 조회")
    r, got = get("dps-query")
    if got is None:
        notes.append("첫 조회는 목록이 아니었음 (HTTP %s)" % r.status_code)
        echo("DPS 2/3 목록이 아니라서 DPS 첫 화면을 열어 SSO 연결을 세우고 다시")
        trace.phase = "dps-wake"
        try:
            wake(session, trace, notes)
        except SsoError as e:
            notes.append("DPS 첫 화면 열기 실패: %s" % e)
        r, got = get("dps-query2")
    if got is None:
        echo("DPS 3/3 화면과 같은 POST 로 다시")
        trace.phase = "dps-post"
        r = request_chain(session, trace, "POST", QUERY_URL, parse_qsl(PARAMS, keep_blank_values=True), QUERY_URL,
                          headers=JSON_HEADERS, plain_post_ok=True)
        got = parse_response(r)
    if got is None:
        if looks_like_login(r):
            why = ("DPS 로그인 화면이 왔습니다 — DPS 가 SSO 세션을 받지 않았습니다. DPS 자체 로그인은 http 라서 비밀번호를 보내지 않았습니다")
        else:
            why = "형식 모름: %s" % (r.headers.get("Content-Type") or "?")
        raise SsoError("SSO 로그인은 됐으나 DPS 가 사진 목록을 주지 않았습니다 (HTTP %s, %s)" % (r.status_code, why), body=r.content)
    if got.total > len(got.rows) and got.total > 10000:
        notes.append("전체 %d개 중 한 번에 1만 개까지만 받았습니다" % got.total)
    return got, r.content


# ── 전체 흐름 ──
@dataclass
class Result:
    listing: Listing | None = None
    raw: bytes = b""
    trace: Trace = field(default_factory=Trace)
    notes: list[str] = field(default_factory=list)
    password_notice: str = ""
    login_ok: bool = False


def run(user_id: str, password: str, echo: Callable[[str], None] = lambda s: None, session: Any = None,
        on_login: Callable[[], None] | None = None, cookie: str = "") -> Result:
    """SSO 로그인 → DPS 사진 목록. cookie 를 주면 로그인 없이 그 쿠키로만 조회. 실패하면 SsoError (res 에 trace)."""
    res = Result()
    s = session or make_session()
    try:
        if cookie:
            s.headers["Cookie"] = cookie
            res.login_ok = True
        else:
            _, res.password_notice = login(s, res.trace, user_id, password, echo, notes=res.notes)
            res.login_ok = True
            if on_login:
                on_login()
        res.listing, res.raw = fetch_list(s, res.trace, echo, res.notes)
        return res
    except SsoError as e:
        e.result = res          # type: ignore[attr-defined]
        raise
    except Exception as e:
        err = SsoError("%s 단계에서 네트워크 요청 실패: %s" % (res.trace.phase, e.__class__.__name__))
        err.result = res        # type: ignore[attr-defined]
        raise err from None
    finally:
        try:
            s.close()
        except Exception:
            pass


# ── 저장 ──
def save_csv(rows: dict[str, tuple[str, str, str]], path: Path) -> Path:
    """엑셀에서 바로 열리는 UTF-8(BOM) CSV. 임시 파일에 쓴 뒤 바꿔 끼운다."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        for k in sorted(rows):
            w.writerow(rows[k])
    os.replace(tmp, path)
    return path


def convert_file(src: Path) -> tuple[Path, int]:
    raw = Path(src).read_bytes()
    for enc in ("utf-8-sig", "cp949"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", "replace")
    rows = rows_from_text(text)
    if not rows:
        return Path(src), 0
    dst = Path(src).with_name(Path(src).stem + "_photos.csv")
    return save_csv(rows, dst), len(rows)


def console_snippet() -> str:
    """브라우저 콘솔용 (마지막 수단) — DPS 화면에서 실행하면 같은 CSV 가 내려받아진다. clip 용으로 ASCII 만."""
    header = json.dumps(",".join(CSV_HEADER))           # 한글은 \\u 이스케이프로
    bom = json.dumps("\ufeff")
    return ("(async()=>{const r=await fetch('/product/prdtInfoTabView.do',{method:'POST',headers:{'Content-Type':"
            "'application/x-www-form-urlencoded; charset=UTF-8','X-Requested-With':'XMLHttpRequest'},body:'" + PARAMS + "'});"
            "const j=await r.json();const NK=" + json.dumps(list(NAME_KEYS)) + ";const m={};"
            "for(const it of (j.list||[])){const s=String(it.SKU||'').replace(/\\s/g,'');let p=String(it.RPST_IMG||'').trim();"
            "if(!s||!p)continue;p=/^https?:/i.test(p)?p:'http://dps.daesang.com'+encodeURI(p);let n='';"
            "for(const k of NK){if(it[k]){n=String(it[k]).trim();break;}}m[s]=[s,p,n];}"
            "const q=v=>'\"'+String(v).replace(/\"/g,'\"\"')+'\"';"
            "const lines=[" + header + "].concat(Object.keys(m).sort().map(k=>m[k].map(q).join(',')));"
            "const b=new Blob([" + bom + "+lines.join('\\r\\n')],{type:'text/csv'});const a=document.createElement('a');"
            "a.download='dps_photos.csv';a.href=URL.createObjectURL(b);document.body.appendChild(a);a.click();a.remove();"
            "console.log('DPS photos: '+Object.keys(m).length+' / total '+j.totalcount);})();")

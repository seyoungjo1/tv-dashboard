"""DPS 제품 사진 목록 → CSV.

원가분석(cost-analyzer) 의 [제품 사진 → DPS에서 바로 가져오기] 와 같은 조회를 한다 (Cost-analyzer/src/js/12-dbmgr.js).
    조회:  http://dps.daesang.com/product/prdtInfoTabView.do  (같은 파라미터, rowCount=10000)
    응답:  {"totalcount": N, "list": [{"SKU": ..., "RPST_IMG": "/upload/prdt/img/...", ...}, ...]}
    사진주소: RPST_IMG 가 상대경로면 http://dps.daesang.com 을 붙인다. 사진 없는 SKU 는 넣지 않는다 (원가분석 parseProdImg 와 같음).

DPS 로 들어가는 길 (SSO 로그인 뒤 — sso.login)
    1. GET  조회 주소 (원가분석 openDpsQuery 와 같은 GET)                 → 목록이면 끝
    2. 포털 http://dsp.daesang.com/portal.nsf/FirstPage/Portal_10 (사람이 DPS 를 클릭해 들어가는 곳) 과 그 프레임·스크립트에서
       DPS 메뉴의 client_id(gwCount.do?empNo=…&client_id=…)를 찾아 https://dsin.daesang.com/sso/auth?client_id=… 를
       클릭한 것처럼 따라간 뒤 1 을 다시 — 포털이 client_id=sso_client 로 들어가는 것과 같은 길이라고 본다 (실서버 확인 전 추정).
       그다음 DPS 로 가는 링크들. 어느 쪽이든 common_sso.js 원문과 단서 문장을 진단에 남긴다.
       (s4bridge 의 SAP 는 다른 길: 그룹웨어 커넥터 에이전트 → 암호화 userid → sso.jsp → MYSAPSSO2)
    3. GET  http://dps.daesang.com/main.do → 전달 폼(숨은 칸만)·location·meta refresh 를 따라간 뒤 1 을 다시
       (2·3 에서 dsin 로그인 화면으로 보내지면 그 주소(HTTPS)로 SSO 로그인을 한 번 더)
    4. POST 조회 주소 (DPS 화면이 쓰는 것과 같은 POST — 비밀번호 없음)       → 목록이면 끝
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

from .sso import (COMPANY_DOMAIN, _LOCATION, SsoError, Trace, _soup, follow_sso_handoff, form_fields, frame_allowed,
                  login, make_session, page_resources, request_chain, safe_url_names)

DOM = "http://dps.daesang.com"
QUERY_URL = DOM + "/product/prdtInfoTabView.do"
MAIN_URL = DOM + "/main.do"
INFO_URL = DOM + "/product/prdtInfo.do"         # 예전 매크로가 쓰던 Referer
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


PORTAL_URL = "http://dsp.daesang.com/portal.nsf/FirstPage/Portal_10?opendocument"
SSO_AUTH = "https://dsin.daesang.com/sso/auth"
DPS_ABS = re.compile(r"""(?i)(?:https?:)?//dps\.daesang\.com[^"'\s<>\\)]*""")
DPS_REL = re.compile(r"""["']([^"'\s<>]*dps[^"'\s<>]*)["']""", re.I)
NOT_PAGE = re.compile(r"(?i)(\.(gif|png|jpe?g|css|js|ico|svg)(\?|$)|/upload/)")
# 메뉴와 상관없는 라이브러리·다국어 문자열 파일 — 지난번엔 이것들로 16개 한도를 다 써서 정작 볼 곳을 못 봤다
LIB_SCRIPT = re.compile(r"(?i)(jquery|_ko\.js|thickbox|dtree|stringcontrol|xmlviewloadingmsg|whoisonline)")
CLIENT_ID = re.compile(r"""(?i)client_id\s*(?:=|:|,)\s*["']?([A-Za-z0-9_.\-]{2,64})""")
SSO_AUTH_ABS = re.compile(r"""(?i)https?://dsin\.daesang\.com/sso/auth\?[^"'\s<>\\]*""")
CLUE = re.compile(r"(?i)(gwCount|client_id|sso/auth|redirect_uri|dps\.daesang|dps%2e|openagent|dbconnector|sso\.jsp|eMatePTK|ssoLogin)")
NOT_CLIENT = {"sso_client", "client_id", "clientid", "undefined", "null"}


def _text(r: Any) -> str:
    return r.content.decode("utf-8", "replace")


def _flat(r: Any) -> str:
    return re.sub(r"\s+", " ", _text(r))


def mask(s: str) -> str:
    """진단 글에서 사번·긴 숫자는 가린다 (client_id 같은 앱 이름은 그대로)."""
    s = re.sub(r"(?i)(emp_?no\s*[=:]\s*[\"']?)[^&\"'\s<>,;)]+", r"\1…", s)
    return re.sub(r"\d{5,}", lambda m: "#" * len(m.group(0)), s)


def follow(session: Any, trace: Trace, url: str, relogin: Callable[[str], Any] | None, referer: str = "") -> Any:
    """링크 하나를 클릭한 것처럼 — GET 뒤 전달 폼·이동을 몇 걸음 따라간다.
    dsin 로 돌려보내지면: 로그인 화면이면 그 주소(HTTPS)로 SSO 로그인을 한 번 더, 아니면 HTTPS 로 한 번 더 연다."""
    r = request_chain(session, trace, "GET", url, referer=referer)
    seen = {r.url}
    relogged = upgraded = False
    for _ in range(8):
        p = urlsplit(r.url)
        if p.hostname == "dsin.daesang.com":
            https_url = "https://" + r.url.split("://", 1)[1]
            if _soup(r.content).select_one("#signin-form") is not None and relogin and not relogged:
                relogged = True
                r = relogin(https_url)
                seen.add(r.url)
                continue
            if p.scheme == "http" and not upgraded:
                upgraded = True
                r = request_chain(session, trace, "GET", https_url, referer=r.url)
                seen.add(r.url)
                continue
        r2, handed = follow_sso_handoff(session, trace, r)
        if not handed:
            r2 = next_hop(session, trace, r)
        if r2 is None or (r2.url in seen and not handed):
            break
        seen.add(r2.url)
        r = r2
    return r


def portal_pages(session: Any, trace: Trace, limit: int = 28) -> list[Any]:
    """포털(Portal_10)과 그 안의 프레임·스크립트 파일을 연다 — DPS 메뉴가 어떻게 들어가는지 보려고 (실행은 안 하고 글자만 읽는다).
    프레임을 먼저, 라이브러리·다국어 파일은 건너뛴다."""
    first = request_chain(session, trace, "GET", PORTAL_URL)
    pages, seen = [first], {PORTAL_URL, first.url}
    pending = list(page_resources(first))
    while pending and len(pages) < limit:
        pending.sort(key=lambda x: 0 if x[1] in ("frame", "iframe") else 1)
        u, kind = pending.pop(0)
        if u in seen or not frame_allowed(u) or (kind == "script" and LIB_SCRIPT.search(urlsplit(u).path)):
            continue
        seen.add(u)
        try:
            r = request_chain(session, trace, "GET", u, referer=first.url)
        except Exception:
            continue
        pages.append(r)
        if kind in ("frame", "iframe"):
            pending.extend(page_resources(r))
    return pages


def dps_links(pages: list[Any]) -> list[str]:
    """페이지 글자에서 DPS 로 가는 주소 후보 — 절대 주소(dps.daesang.com) 먼저, 그다음 'dps' 가 든 상대 주소.
    gwCount.do 는 클릭 수를 세는 곳(응답 '0')이라 맨 뒤로."""
    found: list[str] = []
    for r in pages:
        t = _text(r)
        for m in DPS_ABS.finditer(t):
            u = m.group(0).rstrip(".,;")
            found.append(("http:" + u) if u.startswith("//") else u)
    for r in pages:
        for m in DPS_REL.finditer(_text(r)):
            v = m.group(1)
            if "dps.daesang.com" in v.lower() or not ("/" in v or ".do" in v or ".jsp" in v or ".nsf" in v):
                continue
            found.append(urljoin(r.url, v))
    out = []
    for u in found:
        if _company(u) and not NOT_PAGE.search(u) and not AVOID.search(urlsplit(u).path) and u not in out:
            out.append(u)
    return sorted(out, key=lambda u: "gwcount" in u.lower())


def dps_sso_entries(pages: list[Any]) -> tuple[list[str], list[str]]:
    """DPS 메뉴가 회사 SSO(dsin)로 들어가는 입구 후보 — (주소들, 찾은 client_id 들).
    포털 DPS 메뉴는 gwCount.do?empNo=…&client_id=… 로 클릭 수를 세고, 브라우저는 같은 client_id 로 dsin SSO 를 연다고 본다
    (포털 자신이 client_id=sso_client 로 dsin 에 로그인하는 것과 같은 방식). 아직 실제 서버에서 확인 전인 추정."""
    urls: list[str] = []
    clients: list[str] = []
    for r in pages:
        t = _text(r)
        for m in SSO_AUTH_ABS.finditer(t):
            u = m.group(0).rstrip(".,;")
            q = dict(parse_qsl(urlsplit(u).query, keep_blank_values=True))
            cid = q.get("client_id", "")
            if cid and cid.lower() not in NOT_CLIENT and "+" not in u:
                urls.append("https://" + u.split("://", 1)[1])
        for m in re.finditer(r"(?i)gwCount|dps", t):
            window = t[max(0, m.start() - 300): m.end() + 300]
            for c in CLIENT_ID.finditer(window):
                v = c.group(1)
                if v.lower() not in NOT_CLIENT and v not in clients:
                    clients.append(v)
    clients = clients[:3]
    for cid in clients:
        urls.append(SSO_AUTH + "?" + urlencode({"client_id": cid}))
    return list(dict.fromkeys(urls))[:4], clients


def clue_snippets(pages: list[Any], limit: int = 16) -> list[str]:
    """진단용 — 포털·프레임·스크립트에서 DPS 로 넘어가는 단서(gwCount · client_id · sso/auth · redirect_uri · dps …) 앞뒤 약 300자.
    사번·긴 숫자는 가린다."""
    out: list[str] = []
    for r in pages:
        t = _flat(r)
        name = urlsplit(r.url).path.rsplit("/", 1)[-1] or r.url
        upto = -1
        for m in CLUE.finditer(t):
            if m.start() < upto:
                continue
            a, b = max(0, m.start() - 150), m.end() + 150
            upto = b
            out.append("%s: …%s…" % (name, mask(t[a:b])))
            if len(out) >= limit:
                return out
    return out


def script_source(pages: list[Any], name: str, limit: int = 3000) -> str:
    """진단용 — 스크립트 파일 원문(공백만 줄임). common_sso.js 처럼 짧고 SSO 길을 만드는 파일을 통째로 보려고."""
    for r in pages:
        if urlsplit(r.url).path.lower().endswith("/" + name.lower()):
            t = _flat(r).strip()
            return mask(t[:limit]) + (" …(%d자 중 앞부분)" % len(t) if len(t) > limit else "")
    return ""


def fetch_list(session: Any, trace: Trace, echo: Callable[[str], None], notes: list[str],
               relogin: Callable[[str], Any] | None = None) -> tuple[Listing, bytes]:
    get_url = QUERY_URL + "?" + PARAMS

    def get(phase: str) -> tuple[Any, Listing | None]:
        trace.phase = phase
        r = request_chain(session, trace, "GET", get_url, referer=MAIN_URL, headers=JSON_HEADERS)
        return r, parse_response(r)

    def post(phase: str) -> tuple[Any, Listing | None]:
        """예전 엑셀 매크로(쿠키를 D1 에 넣고 쓰던 것)와 똑같은 요청 — POST · Referer prdtInfo.do · Origin."""
        trace.phase = phase
        r = request_chain(session, trace, "POST", QUERY_URL, parse_qsl(PARAMS, keep_blank_values=True), INFO_URL,
                          headers={**JSON_HEADERS, "Origin": DOM}, plain_post_ok=True)
        return r, parse_response(r)

    if "Cookie" in getattr(session, "headers", {}):
        echo("브라우저 쿠키로 조회 (예전 매크로와 같은 요청)")
        r, got = post("cookie-post")
        if got is not None:
            return got, r.content
    echo("DPS 1/4 사진 목록 조회")
    r, got = get("dps-query")
    if got is None:
        notes.append("첫 조회는 목록이 아니었음 (HTTP %s)" % r.status_code)
        echo("DPS 2/4 포털(Portal_10)에서 DPS 메뉴를 찾아, 클릭한 것처럼 회사 SSO 로 들어가 봅니다")
        trace.phase = "portal"
        try:
            pages = portal_pages(session, trace)
            entries, clients = dps_sso_entries(pages)
            links = dps_links(pages)
            notes.append("포털에서 연 페이지 %d개 · SSO 입구 후보 %d개 · DPS 링크 후보 %d개" % (len(pages), len(entries), len(links)))
            notes.append("DPS client_id: %s" % (", ".join(clients) or "못 찾음"))
            src = script_source(pages, "common_sso.js")
            if src:
                notes.append("common_sso.js 원문: " + src)
            for snip in clue_snippets(pages):
                notes.append("단서 " + snip)
            tries = [("portal-sso", u) for u in entries] + [("portal-link", u) for u in links[:4]]
            for i, (kind, link) in enumerate(tries, 1):
                notes.append("%s %d: %s" % ("SSO 입구" if kind == "portal-sso" else "DPS 링크", i, mask(link if kind == "portal-sso" else safe_url_names(link))))
                trace.phase = "%s%d" % (kind, i)
                try:
                    end = follow(session, trace, link, relogin, referer=PORTAL_URL)
                    notes.append("  → 끝 화면 %s (HTTP %s)" % (safe_url_names(end.url), end.status_code))
                except SsoError as e:
                    notes.append("  → 실패: %s" % e)
                    continue
                r, got = get("dps-query-p%d" % i)
                if got is not None:
                    notes.append("  → 이 길로 DPS 목록을 받았습니다")
                    break
        except SsoError as e:
            notes.append("포털 열기 실패: %s" % e)
    if got is None:
        echo("DPS 3/4 DPS 첫 화면을 열어 SSO 연결을 세우고 다시")
        trace.phase = "dps-wake"
        try:
            follow(session, trace, MAIN_URL, relogin)
        except SsoError as e:
            notes.append("DPS 첫 화면 열기 실패: %s" % e)
        r, got = get("dps-query2")
    if got is None:
        echo("DPS 4/4 화면과 같은 POST 로 다시")
        r, got = post("dps-post")
    if got is None:
        if looks_like_login(r):
            why = ("DPS 로그인 화면이 왔습니다 — DPS 가 SSO 세션을 받지 않았습니다. DPS 자체 로그인은 http 라서 비밀번호를 보내지 않았습니다")
        else:
            why = "형식 모름: %s" % (r.headers.get("Content-Type") or "?")
        raise SsoError("SSO 로그인은 됐으나 DPS 가 사진 목록을 주지 않았습니다 (HTTP %s, %s)" % (r.status_code, why), body=r.content)
    if got.total > len(got.rows) and got.total > 10000:
        notes.append("전체 %d개 중 한 번에 1만 개까지만 받았습니다" % got.total)
    return got, r.content


def page_summary(r: Any) -> list[str]:
    """진단용 화면 요약 — 제목 · 폼(주소·칸 이름, 값 없음) · 이동 주소(쿼리 이름만) · 알림 문장 · 본문 앞부분."""
    out: list[str] = []
    try:
        soup = _soup(r.content)
    except Exception:
        return ["(읽지 못함)"]
    ctype = (getattr(r, "headers", {}) or {}).get("Content-Type", "")
    t = soup.title.get_text(" ", strip=True) if soup.title else ""
    out.append("형식 %s · %d바이트%s" % (ctype or "?", len(r.content), " · 제목 " + t[:60] if t else ""))
    if "javascript" in ctype.lower() or urlsplit(r.url).path.lower().endswith(".js"):
        out.append("코드: %s" % mask(_flat(r).strip()[:200]))
        return out
    for form in soup.select("form")[:4]:
        action = urljoin(r.url, form.get("action") or r.url)
        names = ["%s(%s)" % (e.get("name"), (e.get("type") or "text").lower()) for e in form.select("input[name]")][:12]
        out.append("폼 %s %s 칸: %s" % ((form.get("method") or "get").upper(), safe_url_names(action), ", ".join(names) or "없음"))
    src = "\n".join(sc.get_text() for sc in soup.select("script"))
    locs = [m.group(2) for m in _LOCATION.finditer(src)][:4]
    for loc in locs:
        out.append("이동: %s" % (safe_url_names(urljoin(r.url, loc.replace("\\/", "/"))) if "+" not in loc else loc[:80]))
    for m in list(re.finditer(r"\b(?:alert|confirm)\s*\(\s*([\"'])(.*?)\1", src))[:3]:
        out.append("알림: %s" % m.group(2)[:100])
    for el in soup.select("frame[src], iframe[src], meta[http-equiv]")[:4]:
        out.append("%s: %s" % (el.name, safe_url_names(urljoin(r.url, el.get("src") or el.get("content", "")))))
    for sc in soup.select("script, style"):
        sc.decompose()
    body = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    if body:
        out.append("본문: %s" % body[:160])
    return out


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
        def relogin(url: str) -> Any:
            echo("DPS 가 SSO 로그인 화면으로 보내서 그 주소로 한 번 더 로그인합니다")
            return login(s, res.trace, user_id, password, echo, login_url=url, notes=res.notes)[0]

        res.listing, res.raw = fetch_list(s, res.trace, echo, res.notes, None if cookie else relogin)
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

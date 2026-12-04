"""회사 SSO 로그인 — dswcal/sso.py (cost-analyzer 레포 claude/stoic-babbage-60icda 브랜치, 그 원본은 s4bridge/sso.py) 의 **로그인까지**를 그대로 가져왔다.

길 (s4bridge 가 현장에서 확인한 흐름)
    1. GET  https://dsin.daesang.com/sso/auth?client_id=sso_client            로그인 페이지: #signin-form · #public-key
    2.      공개키(RSA)로 비밀번호 암호화 — forge 와 같은 모양: 임의 키 문자열 → PBKDF2(sha1, 1024, salt=끝 16바이트) → AES-256-CBC(iv=키 끝 16바이트)
            로 base64(비밀번호)를 암호화, 키 문자열은 RSA PKCS1v15 로 (encsymka). user_id 는 평문, user_id_enc 는 빈 값.
    3. POST 로그인 폼 → (리다이렉트만 따라감) → 응답에 sso.daesang.com/ssoLogin.do 로 보내는 폼(eMatePTK · redirect_uri)이 있으면 전달
그 뒤 DPS 로 가는 길은 dps.py.

dswcal 과 다른 점: request_chain 에 plain_post_ok — 비밀번호가 실리지 않는 요청(DPS 조회·숨은 칸만 있는 전달 폼)은 http POST 도 허용.
비밀번호가 실리는 요청은 여전히 HTTPS 로만.

JavaScript 는 실행하지 않는다 — 글자 그대로 적힌 폼·location 만 읽는다. 회사 도메인(daesang.com) 밖으로는
나가지 않는다. 비밀번호·쿠키 값은 어떤 기록에도 적지 않는다 — 로그에는 단계·주소(쿼리 뺌)·상태 코드만.

라이브러리: requests · beautifulsoup4 (bs4) · cryptography (· Windows 에서 truststore).
"""
from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlencode, urljoin, urlsplit

START_URL = "https://dsin.daesang.com/sso/auth?client_id=sso_client"
HOME_URL = "http://dsp.daesang.com/"
COMPANY_DOMAIN = "daesang.com"
GROUPWARE_HOSTS = ("dsp.daesang.com", "dsw.daesang.com", "dspsec.daesang.com")
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
_LITERAL = r'''(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')'''


class SsoError(Exception):
    """어느 단계에서 왜 멈췄는지. body 는 JSON 을 못 받았을 때의 응답 본문 (진단용 — out/last_response.html 에 남긴다)."""

    def __init__(self, message: str, body: bytes = b""):
        super().__init__(message)
        self.body = body


def safe_url(url: str) -> str:
    """로그에 적는 모양 — 쿼리(토큰이 실릴 수 있다)를 뺀다."""
    p = urlsplit(url)
    port = ":%d" % p.port if p.port else ""
    return "%s://%s%s%s" % (p.scheme, p.hostname or "", port, p.path)


def check_url(url: str, https_only: bool = False) -> None:
    p = urlsplit(url)
    host = p.hostname or ""
    if not (host == COMPANY_DOMAIN or host.endswith("." + COMPANY_DOMAIN)):
        raise SsoError("회사 도메인 밖(%s)으로 이동하려 하여 중단했습니다" % host)
    if p.username or p.password or p.scheme not in ("https", "http"):
        raise SsoError("지원하지 않는 요청 주소입니다: %s" % safe_url(url))
    if https_only and p.scheme != "https":
        raise SsoError("아이디/비밀번호가 실리는 요청은 HTTPS 여야 합니다: %s" % safe_url(url))


# ── 비밀번호 암호화 (로그인 페이지의 forge 코드와 같은 모양) ──
def derive_key(key_string: str) -> tuple[bytes, bytes]:
    import hashlib

    raw = key_string.encode("ascii")
    key = hashlib.pbkdf2_hmac("sha1", raw, raw[-16:], 1024, 32)
    return key, key[-16:]


def encrypt_credentials(public_key: str, password: str) -> tuple[str, str]:
    """→ (encsymka, pw_enc). 공개키는 PEM 또는 본문만(공백이 + 로 깨진 것 포함)."""
    import base64

    from cryptography.hazmat.primitives import padding, serialization
    from cryptography.hazmat.primitives.asymmetric import padding as rsa_padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    if "BEGIN PUBLIC KEY" not in public_key:
        public_key = "-----BEGIN PUBLIC KEY-----\n" + public_key.replace(" ", "+") + "\n-----END PUBLIC KEY-----"
    rsa = serialization.load_pem_public_key(public_key.encode("ascii"))
    key_string = base64.b64encode(os.urandom(64)).decode("ascii")
    key, iv = derive_key(key_string)
    try:
        pw_bytes = password.strip().encode("latin-1")       # forge.util.encode64 는 바이트 문자열로 본다
    except UnicodeEncodeError:
        raise SsoError("비밀번호에 Latin-1 밖의 글자(한글 등)가 있어 브라우저와 같은 인코딩을 보장할 수 없습니다") from None
    padder = padding.PKCS7(128).padder()
    padded = padder.update(base64.b64encode(pw_bytes)) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ciphertext = enc.update(padded) + enc.finalize()
    enc_key = rsa.encrypt(key_string.encode("utf-8"), rsa_padding.PKCS1v15())
    return base64.b64encode(enc_key).decode("ascii"), base64.b64encode(ciphertext).decode("ascii")


# ── HTTP ──
@dataclass
class Step:
    method: str
    url: str          # 쿼리 없음
    status: int
    phase: str = ""


def safe_url_names(url: str) -> str:
    """safe_url + 쿼리의 이름만 (값은 뺌) — 진단용. 예: http://x/a.do?client_id&redirect_uri"""
    names = [kv.split("=", 1)[0] for kv in urlsplit(url).query.split("&") if kv]
    if len(names) > 5:
        names = names[:3] + ["…+%d" % (len(names) - 3)]
    return safe_url(url) + ("?" + "&".join(names) if names else "")


@dataclass
class Trace:
    steps: list[Step] = field(default_factory=list)
    phase: str = ""
    pages: list[tuple[str, str, Any]] = field(default_factory=list)     # (단계, 주소, 응답) — 실패 때 화면 요약용. 파일로 남기지 않는다

    def add(self, method: str, url: str, status: int) -> None:
        self.steps.append(Step(method, safe_url_names(url), status, self.phase))

    def keep(self, r: Any) -> None:
        self.pages.append((self.phase, getattr(r, "url", ""), r))

    def rows(self) -> list[list[Any]]:
        return [[s.phase, s.method, s.url, s.status] for s in self.steps]


def make_session() -> Any:
    """requests.Session — Windows 면 truststore 로 회사 인증서를 Windows 저장소에서 읽는다."""
    if os.name == "nt":
        try:
            import truststore  # type: ignore

            truststore.inject_into_ssl()
        except Exception:
            pass
    import requests

    s = requests.Session()
    s.headers.update(BROWSER_HEADERS)
    return s


def request_chain(session: Any, trace: Trace, method: str, url: str, data: Any = None, referer: str = "",
                  headers: dict[str, str] | None = None, plain_post_ok: bool = False) -> Any:
    """HTTP 리다이렉트만 따라간다 — HTML/JS 의 이동은 여기서 추측하지 않는다.
    plain_post_ok: 비밀번호가 실리지 않는 POST(DPS 조회 등)만 True 로 — http 로도 보낸다."""
    for _ in range(12):
        p = urlsplit(url)
        callback = (method == "POST" and p.scheme == "http" and p.hostname == "sso.daesang.com" and p.path == "/ssoLogin.do"
                    and data is not None and {n for n, _ in data} == {"eMatePTK", "redirect_uri"})
        check_url(url, https_only=(method == "POST" and not callback and not plain_post_ok))
        h = dict(headers or {})
        if referer:
            h["Referer"] = referer
        r = session.request(method, url, data=data, headers=h, timeout=(15, 60), allow_redirects=False)
        trace.add(method, url, r.status_code)
        trace.keep(r)
        loc = r.headers.get("Location")
        if r.status_code in (301, 302, 303, 307, 308) and loc:
            nxt = urljoin(r.url, loc)
            if r.status_code == 303 or (r.status_code in (301, 302) and method == "POST"):
                method, data = "GET", None
            referer, url = r.url, nxt
            continue
        return r
    raise SsoError("HTTP 리다이렉트가 너무 많아 중단했습니다")


def _soup(content: bytes) -> Any:
    from bs4 import BeautifulSoup

    return BeautifulSoup(content, "html.parser")


def form_fields(form: Any) -> list[tuple[str, str]]:
    fields = []
    for el in form.select("input[name]"):
        kind = (el.get("type") or "text").lower()
        if el.has_attr("disabled") or kind in ("submit", "button", "file", "reset"):
            continue
        if kind in ("checkbox", "radio") and not el.has_attr("checked"):
            continue
        fields.append((el["name"], el.get("value", "")))
    return fields


def follow_sso_handoff(session: Any, trace: Trace, r: Any) -> tuple[Any, bool]:
    """로그인 응답의 sso.daesang.com/ssoLogin.do 전달 폼(eMatePTK · redirect_uri)만 보낸다."""
    soup = _soup(r.content)
    for form in soup.select("form"):
        action = urljoin(r.url, form.get("action") or r.url)
        p = urlsplit(action)
        fields = form_fields(form)
        if (p.hostname == "sso.daesang.com" and p.path == "/ssoLogin.do" and p.scheme in ("http", "https")
                and (form.get("method") or "get").lower() == "post" and {n for n, _ in fields} == {"eMatePTK", "redirect_uri"}):
            if not all(v for _, v in fields):
                raise SsoError("로그인 SSO 전달 폼의 값이 비어 있습니다")
            source = soup.get_text() + "".join(s.get_text() for s in soup.select("script"))
            use_get = (re.search(r"saeromLoginUseClientIdFlag\s*=\s*true", source)
                       and re.search(r"saeromLoginUseYn\s*=\s*[\"\x27]Y[\"\x27]", source))
            if use_get:
                return request_chain(session, trace, "GET", action + "?" + urlencode(fields), referer=r.url), True
            return request_chain(session, trace, "POST", action, fields, r.url), True
    return r, False


def page_resources(r: Any) -> list[tuple[str, str]]:
    """글자 그대로의 script/frame/iframe src + 단순 document.write 이어붙임. JS 실행 없음."""
    soup = _soup(r.content)
    sources = [str(soup)]
    script = "\n".join(s.get_text() for s in soup.select("script"))
    constants: dict[str, Any] = {}
    for m in re.finditer(r"\bvar\s+(\w+)\s*=\s*(" + _LITERAL + r")\s*;", script):
        try:
            constants[m.group(1)] = ast.literal_eval(m.group(2).replace("\\/", "/"))
        except (SyntaxError, ValueError):
            pass
    if 'flag = flag.split("=")[1]' in script:
        constants["flag"] = r.url.split("=", 1)[1].split("=", 1)[0] if "=" in r.url else "undefined"
    token_pattern = _LITERAL + r"|\b[A-Za-z_]\w*\b"
    for m in re.finditer(r"document\.write\((.*?)\)\s*;", script, re.S):
        expr = m.group(1).strip()
        pieces, end, valid = [], 0, True
        for tok in re.finditer(token_pattern, expr):
            if expr[end:tok.start()].strip() not in ("", "+"):
                valid = False
                break
            v = tok.group()
            if v[0] in ("\"", "'"):
                try:
                    pieces.append(ast.literal_eval(v.replace("\\/", "/")))
                except (SyntaxError, ValueError):
                    valid = False
                    break
            elif v in constants:
                pieces.append(constants[v])
            else:
                valid = False
                break
            end = tok.end()
        if valid and not expr[end:].strip():
            sources.append("".join(pieces))
    out: list[tuple[str, str]] = []
    for src in sources:
        for el in _soup(src.encode("utf-8")).select("script[src], frame[src], iframe[src]"):
            if el.get("src"):
                out.append((urljoin(r.url, el["src"]), el.name))
    return list(dict.fromkeys(out))


def frame_allowed(url: str) -> bool:
    p = urlsplit(url)
    if re.search(r"(?i)(logout|logoff|signout|invalidate|delete|remove)", p.path):
        return False
    return p.hostname in ("dsp.daesang.com", "dsw.daesang.com")


# ── 비밀번호 변경 안내 ("비밀번호 변경 3일 전입니다" 확인창) ──
# 브라우저에서는 alert/confirm 으로 떠서 [확인] 을 눌러야 넘어갔고, 예전 selenium 코드는 여기서 UnexpectedAlertPresent 오류로 죽었다.
# 여기서는 JS 를 실행하지 않으므로 창 자체가 막지는 않는다 — 다만 그 페이지가 [확인] 뒤에 가는 길(폼·location·링크)을 글자로 적어 뒀으면
# 그 길을 따라가고, 안내가 떴다는 사실을 Result.password_notice 로 알린다 (비밀번호를 바꾸라는 뜻이므로 사람이 알아야 한다).
PW_NOTICE = re.compile(r"(비밀번호|패스워드|password)[^\n\"'<>.]{0,60}?(변경|만료|바꾸|갱신|expire|change)", re.I)
PW_NOTICE_HINT = re.compile(r"(\d+\s*일|D\s*-\s*\d|만료|기간|경과|지났|expire|days?)", re.I)
PW_CHANGE_TARGET = re.compile(r"(?i)(chg|change|modify|update|reset|renew|pwd|passw|password|비밀번호)")
CONTINUE_WORDS = re.compile(r"(확인|나중에|다음에|계속|건너|later|skip|continue|\bok\b)", re.I)
_LOCATION = re.compile(r'''(?:window\.|parent\.|top\.|document\.)?location(?:\.href)?\s*=\s*(["'])(.*?)\1''')


def _short(text: str, n: int = 120) -> str:
    t = re.sub(r"\s+", " ", text).strip()
    return t if len(t) <= n else t[:n] + "…"


def password_notice(r: Any) -> str:
    """응답에 '비밀번호 변경 n일 전' 같은 안내가 있으면 그 문장(짧게), 없으면 ''. 메뉴의 '비밀번호 변경' 글자만으로는 안 잡는다."""
    try:
        soup = _soup(r.content)
    except Exception:
        return ""
    scripts = "\n".join(sc.get_text() for sc in soup.select("script"))
    for m in re.finditer(r"\b(?:alert|confirm)\s*\(\s*(" + _LITERAL + r")", scripts):
        try:
            text = ast.literal_eval(m.group(1).replace("\\/", "/"))
        except (SyntaxError, ValueError):
            continue
        if isinstance(text, str) and PW_NOTICE.search(text) and PW_NOTICE_HINT.search(text):
            return _short(text)
    for sc in soup.select("script, style"):
        sc.decompose()
    body = soup.get_text(" ", strip=True)
    for m in PW_NOTICE.finditer(body):
        window = body[max(0, m.start() - 20): m.end() + 40]
        if PW_NOTICE_HINT.search(window):
            return _short(window)
    return ""


def continue_past_notice(session: Any, trace: Trace, r: Any) -> tuple[Any, str]:
    """안내 페이지에서 [확인] 이 가는 길을 글자로 찾아 따라간다 → (응답, 어떻게). 못 찾으면 (r, '')."""
    soup = _soup(r.content)
    source = "\n".join(sc.get_text() for sc in soup.select("script"))
    # 1) 폼 — 비밀번호 입력란이 없고, 비밀번호 변경 화면으로 가지 않는 것. 단추 글자에 확인/나중에 가 있으면 우선
    cands: list[tuple[int, str, list[tuple[str, str]], str]] = []
    for form in soup.select("form"):
        if form.get("id") == "signin-form" or form.select_one("input[type=password]") is not None:
            continue
        action = urljoin(r.url, form.get("action") or r.url)
        p = urlsplit(action)
        host = p.hostname or ""
        if not (host == COMPANY_DOMAIN or host.endswith("." + COMPANY_DOMAIN)):
            continue
        if PW_CHANGE_TARGET.search(p.path) or re.search(r"(?i)(logout|logoff|signout)", p.path):
            continue
        fields = form_fields(form)
        if any(PW_CHANGE_TARGET.search(n + "=" + v) for n, v in fields if n.lower() not in ("redirect_uri", "returnurl", "return_url")):
            continue
        label = " ".join(e.get("value", "") + " " + e.get_text(" ", strip=True) for e in form.select("input[type=submit], button, a"))
        method = (form.get("method") or "get").upper()
        cands.append((0 if CONTINUE_WORDS.search(label) else 1, action, fields, method))
    if cands:
        cands.sort(key=lambda c: c[0])
        _, action, fields, method = cands[0]
        if method == "POST":
            return request_chain(session, trace, "POST", action, fields, r.url), "form"
        return request_chain(session, trace, "GET", action + ("?" + urlencode(fields) if fields else ""), referer=r.url), "form"
    # 2) 스크립트의 location = '…' (비밀번호 변경·로그아웃 쪽은 뺀다)
    for m in _LOCATION.finditer(source):
        target = m.group(2).replace("\\/", "/")
        if "+" in target or not target:
            continue
        url = urljoin(r.url, target)
        p = urlsplit(url)
        host = p.hostname or ""
        if ((host == COMPANY_DOMAIN or host.endswith("." + COMPANY_DOMAIN)) and not PW_CHANGE_TARGET.search(p.path)
                and not re.search(r"(?i)(logout|logoff|signout)", p.path) and url != r.url):
            return request_chain(session, trace, "GET", url, referer=r.url), "location"
    # 3) 확인/나중에 링크
    for a in soup.select("a[href]"):
        href = a["href"].strip()
        if href.lower().startswith(("javascript:", "#", "mailto:")):
            continue
        if not CONTINUE_WORDS.search(a.get_text(" ", strip=True) + " " + (a.get("title") or "")):
            continue
        url = urljoin(r.url, href)
        p = urlsplit(url)
        host = p.hostname or ""
        if (host == COMPANY_DOMAIN or host.endswith("." + COMPANY_DOMAIN)) and not PW_CHANGE_TARGET.search(p.path):
            return request_chain(session, trace, "GET", url, referer=r.url), "link"
    return r, ""


def login(session: Any, trace: Trace, user_id: str, password: str, echo: Callable[[str], None], login_url: str = START_URL,
          notes: list[str] | None = None) -> tuple[Any, str]:
    """SSO 1~3단계 → (로그인 뒤 마지막 응답, 비밀번호 변경 안내 문장 또는 '')."""
    notes = notes if notes is not None else []
    trace.phase = "login-page"
    check_url(login_url, https_only=True)
    echo("SSO 1/3 로그인 페이지")
    r = request_chain(session, trace, "GET", login_url)
    if r.status_code != 200:
        raise SsoError("로그인 페이지 HTTP %s" % r.status_code)
    soup = _soup(r.content)
    form, public = soup.select_one("#signin-form"), soup.select_one("#public-key")
    if form is None or public is None or not public.get("value"):
        raise SsoError("로그인 폼(#signin-form)·공개키(#public-key)를 찾지 못했습니다 — 페이지 모양이 바뀌었을 수 있습니다")
    if (form.get("method") or "get").lower() != "post":
        raise SsoError("로그인 폼의 전송 방식이 POST 가 아닙니다")
    fields = form_fields(form)
    need = {"encsymka", "c_r_t", "user_id", "user_id_enc", "pw_enc"}
    if not need.issubset({n for n, _ in fields}):
        raise SsoError("로그인 폼의 입력 항목이 알던 구조(%s)와 다릅니다: %s" % (", ".join(sorted(need)), ", ".join(n for n, _ in fields)))
    action = urljoin(r.url, form.get("action") or r.url)
    check_url(action, https_only=True)

    trace.phase = "login-post"
    echo("SSO 2/3 공개키로 비밀번호 암호화 · 로그인")
    enc_key, enc_pw = encrypt_credentials(public["value"], password)
    repl = {"encsymka": enc_key, "user_id": user_id, "user_id_enc": "", "pw_enc": enc_pw}
    fields = [(n, repl.get(n, v)) for n, v in fields]
    r = request_chain(session, trace, "POST", action, fields, r.url)
    notice = password_notice(r)
    trace.phase = "sso-handoff"
    echo("SSO 3/3 회사 포털로 전달")
    r, handed = follow_sso_handoff(session, trace, r)
    if notice:
        echo("※ 비밀번호 변경 안내가 떴습니다: %s — [확인] 을 누른 것처럼 계속 갑니다" % notice)
        notes.append("비밀번호 변경 안내: %s" % notice)
        if not handed:
            trace.phase = "password-notice"
            r, how = continue_past_notice(session, trace, r)
            if how:
                notes.append("안내창을 %s 으로 지나감" % {"form": "폼", "location": "이동 주소", "link": "링크"}.get(how, how))
                r, handed = follow_sso_handoff(session, trace, r)
            else:
                notes.append("안내 페이지에서 [확인] 이 가는 길을 못 찾아 그대로 진행")
    elif not handed:
        notice = password_notice(r)
        if notice:
            echo("※ 비밀번호 변경 안내가 떴습니다: %s" % notice)
            notes.append("비밀번호 변경 안내: %s" % notice)
    if _soup(r.content).select_one("#signin-form") is not None:
        raise SsoError("로그인 뒤에도 로그인 폼이 다시 나왔습니다 — 아이디·비밀번호가 틀렸거나 비밀번호 변경 요구일 수 있습니다"
                       + (" (안내: %s)" % notice if notice else ""))
    if r.status_code >= 400:
        raise SsoError("로그인 응답 HTTP %s" % r.status_code)
    return r, notice



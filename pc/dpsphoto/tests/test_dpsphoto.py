"""dpsphoto — 가짜 requests 세션으로 SSO 로그인(dswcal 과 같은 길) → DPS 사진 목록 → CSV 흐름을 밟는다.
실행: python -m unittest discover -s tests -t .   (pc/dpsphoto 폴더에서)"""
from __future__ import annotations

import base64
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from dpsphoto import account, cli, dps, sso, ui, update

PW = "Secret!1"
DPS_JSON = json.dumps({"totalcount": 4, "list": [
    {"SKU": "1000029", "PRDT_NM": "청정원 \"순창\" 고추장, 1kg", "RPST_IMG": "/upload/prdt/img/a b.jpg", "BRAND": "x"},
    {"SKU": "1000043", "PRDT_NM": "사진 없음", "RPST_IMG": ""},
    {"SKU": " 1000050", "MATE_NM": "된장", "RPST_IMG": "http://dps.daesang.com/upload/b.jpg"},
    {"SKU": "", "RPST_IMG": "/z.jpg"}]}, ensure_ascii=False)


def _rsa_pem():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    return pem, key


class _Resp:
    def __init__(self, url, status=200, body="", headers=None):
        self.url, self.status_code, self.content, self.headers = url, status, body.encode("utf-8"), headers or {}


class FakeSession:
    """mode: 'sso' = SSO 로그인만으로 DPS 가 목록을 준다 · 'wake' = DPS 첫 화면의 전달 폼을 거쳐야 · 'post' = GET 은 안 되고 POST 만 ·
    'never' = DPS 가 끝내 자기 로그인 화면(http)을 낸다"""

    HANDOFF = ('<form method="post" action="http://sso.daesang.com/ssoLogin.do"><input name="eMatePTK" value="PTK1">'
               '<input name="redirect_uri" value="http://dsp.daesang.com/"></form>')
    DPS_LOGIN = ('<html><form method="post" action="/login/loginProc.do"><input name="userId" type="text">'
                 '<input name="userPw" type="password"></form></html>')

    def __init__(self, pem, key, mode="sso"):
        self.pem, self.key, self.mode = pem, key, mode
        self.headers, self.calls = {}, []
        self.sso_ok = self.dps_ok = self.closed = False

    def close(self):
        self.closed = True

    def _decrypt(self, data):
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.asymmetric import padding as rsa_padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        d = dict(data)
        ks = self.key.decrypt(base64.b64decode(d["encsymka"]), rsa_padding.PKCS1v15()).decode("utf-8")
        k, iv = sso.derive_key(ks)
        dec = Cipher(algorithms.AES(k), modes.CBC(iv)).decryptor()
        un = padding.PKCS7(128).unpadder()
        plain = un.update(dec.update(base64.b64decode(d["pw_enc"])) + dec.finalize()) + un.finalize()
        return d["user_id"], base64.b64decode(plain).decode("latin-1")

    def _dps_allowed(self):
        if "Cookie" in self.headers:
            return self.headers["Cookie"] == "JSESSIONID=good"
        return {"sso": self.sso_ok, "wake": self.dps_ok, "portal": self.dps_ok, "gw": self.dps_ok, "post": self.sso_ok, "never": False}[self.mode]

    def request(self, method, url, data=None, headers=None, timeout=None, allow_redirects=True):
        assert allow_redirects is False
        self.calls.append((method, url, data, headers or {}))
        p = urlsplit(url)
        host, path, q = p.hostname, p.path, parse_qs(p.query, keep_blank_values=True)
        if host == "dsin.daesang.com" and path in ("", "/") and self.mode == "never":
            return _Resp(url, 200, "<html><title>대상 SSO</title>포털 홈</html>")
        if host == "dsin.daesang.com" and path == "/sso/auth":
            self.client = q.get("client_id", [""])[0]
            if self.mode == "gw" and self.sso_ok:     # 실제로 본 모양: 이미 로그인된 dsin 의 'SSO 처리중' 화면 — 칸 없는 폼 + 실패 시 location
                assert self.client == "PMS_01" and q.get("response_type") == ["code"], url
                return _Resp(url, 200, '<title>통합로그인 (SSO)</title><form name="f" method="post" '
                             'action="http://dps.daesang.com/ssoIndex.do?code=C2"></form>'
                             '<script>if (ok) { document.f.submit(); } else { location.href = "https://dsin.daesang.com/"; }</script>')
            return _Resp(url, 200, '<form id="signin-form" method="post" action="/sso/login">'
                         '<input name="encsymka"><input name="c_r_t" value="CSRF1"><input name="user_id">'
                         '<input name="user_id_enc"><input name="pw_enc"></form><input id="public-key" value="%s">' % self.pem)
        if host == "dsin.daesang.com" and path == "/sso/login" and method == "POST":
            assert p.scheme == "https"
            if self._decrypt(data) != ("me", PW):
                return _Resp(url, 200, '<form id="signin-form" method="post"></form>틀립니다')
            self.sso_ok = True
            if getattr(self, "client", "") == "dps_client":       # DPS 가 보낸 SSO 로그인 → 코드 들고 DPS 로
                return _Resp(url, 302, "", {"Location": "http://dps.daesang.com/sso/callback.do?code=C1"})
            return _Resp(url, 200, self.HANDOFF)
        if host == "sso.daesang.com" and path == "/ssoLogin.do":
            return _Resp(url, 302, "", {"Location": "http://dsp.daesang.com/"})
        if host == "dsp.daesang.com" and path == "/portal.nsf/FirstPage/Portal_10" and self.mode == "portal":
            return _Resp(url, 200, '<frameset><frame src="/portal.nsf/menu?OpenForm"><frame src="/logout.nsf"></frameset>')
        if host == "dsp.daesang.com" and path == "/portal.nsf/FirstPage/Portal_10" and self.mode == "gw":   # 실제로 본 모양
            return _Resp(url, 200, '<script src="/gw_resource/js/link/jquery.js"></script>'
                         '<script src="/gw_resource/js/link/common_sso.js"></script>'
                         + "var urls = \"#PLMplmcounthttp://dsin.daesang.com/sso/auth?response_type=code&client_id=PLM_02"
                         "#우리제품정보dps_counthttp://dps.daesang.com/gwCount.do?empNo=123456&client_id=PMS_01"
                         "#DSDP https://dsin.daesang.com/sso/auth?response_type=code&client_id=EPS_04\";"
                         + ''.join('<a href="http://dspsec.daesang.com/emate_app/dbconnector.nsf/c%d?OpenAgent">x</a>' % i for i in range(20))
                         + '<form name="h"><input type="hidden" name="eMatePTK" value="SECRETPTKVALUE123"></form>'
                         '<a href="#" onclick="hotlinkclick(\'9\',\'http://dsin.daesang.com/sso/auth?response_type=code&amp;client_id=PMS_01\')">'
                         '우리제품정보</a>')
        if host == "dsp.daesang.com" and path.endswith("/jquery.js"):
            raise AssertionError("라이브러리 파일은 열지 않는다")
        if host == "dsp.daesang.com" and path.endswith("/common_sso.js"):
            return _Resp(url, 200, 'function goSso(u){ $.get(u); window.open("https://dsin.daesang.com/sso/auth?client_id=" + cid); }',
                         {"Content-Type": "application/x-javascript"})
        if host == "dps.daesang.com" and path == "/ssoIndex.do" and method == "POST":
            assert q.get("code") == ["C2"] and not data
            self.dps_ok = True
            return _Resp(url, 302, "", {"Location": "http://dps.daesang.com/main.do"})
        if host == "dps.daesang.com" and path == "/gwCount.do":
            return _Resp(url, 200, "0")
        if host == "dsp.daesang.com" and path == "/portal.nsf/menu":
            return _Resp(url, 200, '<a href="#" onclick="window.open(\'http://dps.daesang.com/sso/entry.do?from=portal\')">DPS</a>'
                         '<img src="/img/dps_logo.gif">')
        if host == "dsp.daesang.com" and path == "/logout.nsf":
            raise AssertionError("로그아웃 프레임을 열면 안 된다")
        if host == "dsp.daesang.com":
            return _Resp(url, 200, "<html>home</html>")
        if host == "dps.daesang.com" and path == "/sso/entry.do":     # DPS 의 SSO 입구 → http dsin 으로
            return _Resp(url, 302, "", {"Location": "http://dsin.daesang.com/sso/auth?client_id=dps_client&redirect_uri=x"})
        if host == "dps.daesang.com" and path == "/main.do":
            if self.mode == "wake" and self.sso_ok:     # DPS 의 SSO 연결: 숨은 칸만 있는 폼을 스스로 보내는 화면
                return _Resp(url, 200, '<body onload="document.f.submit()"><form name="f" method="post" '
                             'action="http://sso.daesang.com/agent/ssoCheck.do"><input type="hidden" name="returnUrl" '
                             'value="http://dps.daesang.com/sso/callback.do"></form></body>')
            if self.mode == "never":                    # 실제로 본 모양: DPS 첫 화면이 dsin 홈으로 보낸다
                return _Resp(url, 200, '<script>alert("로그인이 필요합니다");location.href="http://dsin.daesang.com";</script>')
            return _Resp(url, 200, "<html>dps main</html>")
        if host == "sso.daesang.com" and path == "/agent/ssoCheck.do" and method == "POST":
            assert self.sso_ok and dict(data)["returnUrl"].endswith("/sso/callback.do")
            return _Resp(url, 302, "", {"Location": "http://dps.daesang.com/sso/callback.do?token=T1"})
        if host == "dps.daesang.com" and path == "/sso/callback.do":
            self.dps_ok = True
            return _Resp(url, 302, "", {"Location": "http://dps.daesang.com/main.do"})
        if host == "dps.daesang.com" and path == "/product/prdtInfoTabView.do":
            form = q if method == "GET" else {k: [v] for k, v in data}
            assert form["rowCount"] == ["10000"] and form["tabNm"] == ["ALL"]
            if method == "GET" and self.mode == "post":
                return _Resp(url, 405, "<html>Method Not Allowed</html>")
            if self._dps_allowed():
                return _Resp(url, 200, DPS_JSON, {"Content-Type": "application/json;charset=UTF-8"})
            if self.mode == "never":
                return _Resp(url, 200, '<script>location.href="http://dsin.daesang.com";</script>', {"Content-Type": "text/html;charset=UTF-8"})
            return _Resp(url, 200, self.DPS_LOGIN, {"Content-Type": "text/html"})
        if host == "dps.daesang.com" and (path.startswith("/upload/") or path.startswith("/pimprd/")):
            from urllib.parse import unquote_to_bytes
            raw = unquote_to_bytes(path)
            try:
                name = raw.decode(getattr(self, "img_enc", "utf-8"))
            except UnicodeDecodeError:
                name = ""
            if name in ("/upload/prdt/img/a b.jpg", "/upload/b.jpg", "/pimprd/final/1108550/v1/simul/홍초저당 석류1.5L.jpg"):
                return _Resp(url, 200, "JPEG", {"Content-Type": "image/jpeg"})
            return _Resp(url, 404, "<html>없음</html>", {"Content-Type": "text/html"})
        if host == "dps.daesang.com" and path == "/login/loginProc.do":
            raise AssertionError("DPS 자체 로그인(http)에 비밀번호를 보내면 안 된다")
        raise AssertionError("뜻밖의 요청 %s %s" % (method, url))

    def assert_no_plain_password(self, tc):
        for method, url, data, _ in self.calls:
            blob = url + json.dumps(data or [], ensure_ascii=False)
            tc.assertNotIn(PW, blob, "비밀번호 원문이 요청에 실렸다: %s" % url)
            if data and any(k in ("pw_enc", "encsymka") for k, _ in data):
                tc.assertTrue(url.startswith("https://"))


class FlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pem, cls.key = _rsa_pem()

    def _run(self, mode, **kw):
        s = FakeSession(self.pem, self.key, mode)
        logins = []
        try:
            res = dps.run("me", kw.pop("pw", PW), session=s, on_login=lambda: logins.append(1), **kw)
        finally:
            s.assert_no_plain_password(self)
            self.assertTrue(s.closed)
        return res, s, logins

    def _check_rows(self, res):
        rows = res.listing.rows
        self.assertEqual(sorted(rows), ["1000029", "1000050"])
        self.assertEqual(rows["1000029"], ("1000029", "http://dps.daesang.com/upload/prdt/img/a%20b.jpg", '청정원 "순창" 고추장, 1kg'))
        self.assertEqual(rows["1000050"][1], "http://dps.daesang.com/upload/b.jpg")
        self.assertEqual(res.listing.total, 4)
        self.assertIn("PRDT_NM", res.listing.keys)

    def test_sso_session_accepted(self):
        res, s, logins = self._run("sso")
        self._check_rows(res)
        self.assertEqual(logins, [1])
        self.assertEqual(sum(1 for c in s.calls if "prdtInfoTabView" in c[1]), 1)

    def test_needs_dps_wake(self):
        res, s, _ = self._run("wake")
        self._check_rows(res)
        self.assertTrue(any("/agent/ssoCheck.do" in c[1] and c[0] == "POST" for c in s.calls))

    def test_portal_link_then_dsin_relogin(self):
        res, s, _ = self._run("portal")
        self._check_rows(res)
        urls = [c[1] for c in s.calls]
        self.assertTrue(any("/portal.nsf/menu" in u for u in urls))
        self.assertTrue(any(u.startswith("https://dsin.daesang.com/sso/auth?client_id=dps_client") for u in urls))
        self.assertEqual(sum(1 for c in s.calls if c[0] == "POST" and "dsin" in c[1]), 2)     # 처음 + DPS 용 한 번 더
        self.assertFalse(any("dps_logo" in u for u in urls))

    def test_portal_client_id_to_dsin_sso(self):
        res, s, _ = self._run("gw")
        self._check_rows(res)
        urls = [c[1] for c in s.calls]
        self.assertIn("https://dsin.daesang.com/sso/auth?response_type=code&client_id=PMS_01", urls)
        self.assertIn("http://dps.daesang.com/ssoIndex.do?code=C2", urls)
        self.assertEqual(sum(1 for c in s.calls if c[0] == "POST" and "dsin" in c[1]), 1)     # 로그인은 처음 한 번뿐
        self.assertFalse(any("gwCount" in u or "PLM_02" in u or "EPS_04" in u for u in urls))
        notes = "\n".join(res.notes)
        self.assertIn("DPS client_id: PMS_01", notes)
        self.assertIn("우리제품정보", notes)                      # OpenAgent 20개가 있어도 DPS 단서가 나온다
        self.assertNotIn("SECRETPTKVALUE123", notes)
        self.assertIn("common_sso.js 원문: function goSso", notes)
        self.assertIn("empNo=…", notes)
        self.assertNotIn("123456", notes)
        self.assertIn("이 길로 DPS 목록을 받았습니다", notes)

    def test_image_check_picks_euc_kr(self):
        items = [{"SKU": "1108550", "RPST_IMG": "/pimprd/final/1108550/v1/simul/홍초저당 석류1.5L.jpg"},
                 {"SKU": "1000050", "RPST_IMG": "/upload/b.jpg"}]
        lst = dps.Listing(dps.rows_from_list(items), 2, ["SKU", "RPST_IMG"], items)
        self.assertIn("%ED%99%8D%EC%B4%88", lst.rows["1108550"][1])          # 원가분석과 같은 UTF-8
        for enc, want in (("utf-8", "%ED%99%8D%EC%B4%88"), ("cp949", "%C8%AB%C3%CA")):
            s = FakeSession(self.pem, self.key, "sso")
            s.img_enc = enc
            notes = []
            got = dps.check_images(s, sso.Trace(), lst, notes)
            self.assertIn(want, got.rows["1108550"][1], notes)
            self.assertEqual(got.enc, enc)
            self.assertEqual(got.rows["1000050"][1], "http://dps.daesang.com/upload/b.jpg")
            self.assertTrue(any("사진 확인" in n for n in notes))
        with tempfile.TemporaryDirectory() as d:
            p, _, _ = dps.save_all_csv(items, Path(d) / "x.csv", "cp949")
            self.assertIn("%C8%AB%C3%CA", p.read_text(encoding="utf-8-sig"))

    def test_post_only(self):
        res, s, _ = self._run("post")
        self._check_rows(res)
        self.assertEqual([c[0] for c in s.calls if "prdtInfoTabView" in c[1]][-1], "POST")

    def test_never_stops_without_sending_password(self):
        with self.assertRaises(sso.SsoError) as cm:
            self._run("never")
        e = cm.exception
        self.assertIn("형식 모름", str(e))
        summaries = [dps.page_summary(r) for _, _, r in e.result.trace.pages]
        self.assertTrue(any("이동: http://dsin.daesang.com" in line for sm in summaries for line in sm))
        self.assertTrue(e.body)
        self.assertTrue(e.result.login_ok)
        self.assertTrue(any(r[0] == "dps-post" for r in e.result.trace.rows()))

    def test_wrong_password(self):
        with self.assertRaises(sso.SsoError) as cm:
            self._run("sso", pw="nope")
        self.assertFalse(cm.exception.result.login_ok)

    def test_cookie_only(self):
        s = FakeSession(self.pem, self.key, "never")
        res = dps.run("", "", session=s, cookie="JSESSIONID=good")
        self._check_rows(res)
        self.assertFalse(any("dsin" in c[1] for c in s.calls))


class FileTests(unittest.TestCase):
    def test_csv_shape(self):
        with tempfile.TemporaryDirectory() as d:
            p = dps.save_csv({"2": ("2", "http://x/2.jpg", "가, \"나\""), "1": ("1", "http://x/1.jpg", "")}, Path(d) / "a" / "o.csv")
            raw = p.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            rows = list(csv.reader(raw.decode("utf-8-sig").splitlines()))
            self.assertEqual(rows, [["SKU", "사진주소"], ["1", "http://x/1.jpg"], ["2", "http://x/2.jpg"]])

    def test_convert_product_images_and_raw(self):
        with tempfile.TemporaryDirectory() as d:
            a = Path(d) / "product_images.json"
            a.write_text('{"1000029":"http://dps.daesang.com/u/a.jpg"}', encoding="utf-8")
            b = Path(d) / "saved.txt"
            b.write_text('{"SKU":"7","PRDT_NM":"햇반","RPST_IMG":"/u/7.jpg"},{"SKU":"8","RPST_IMG":""}', encoding="cp949")
            self.assertEqual(dps.convert_file(a)[1], 1)
            p, n = dps.convert_file(b)
            self.assertEqual(n, 1)
            self.assertIn("7,http://dps.daesang.com/u/7.jpg\n", p.read_text(encoding="utf-8-sig").replace("\r\n", "\n"))

    def test_console_snippet_is_ascii(self):
        s = dps.console_snippet()
        s.encode("ascii")
        self.assertIn("\\uc0ac\\uc9c4", s)          # 사진


class CliTests(unittest.TestCase):
    def test_quiet_without_account(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cli, "ROOT", Path(d)):
            self.assertEqual(cli.cmd_fetch(True, Path(d) / "o.csv"), 2)

    def test_fresh_account_saved_after_login_and_csv_written(self):
        pem, key = _rsa_pem()
        s = FakeSession(pem, key, "sso")
        saved = []
        real_run = dps.run
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(cli, "ROOT", Path(d)), \
                mock.patch.object(cli, "ask_account", return_value=("me", PW)), \
                mock.patch("dpsphoto.account.save", side_effect=lambda root, u, p: saved.append(u) or {"path": "x"}), \
                mock.patch.object(dps, "run", side_effect=lambda *a, **k: real_run(*a, session=s, **k)):
            rc = cli.cmd_fetch(False, Path(d) / "o.csv")
            self.assertEqual(rc, 0)
            self.assertEqual(saved, ["me"])
            self.assertIn("1000029", (Path(d) / "o.csv").read_text(encoding="utf-8-sig"))

    def test_out_path(self):
        self.assertEqual(cli.out_path("C:/x/y.csv").name, "y.csv")
        self.assertEqual(cli.out_path("sub").name, "dps_photos.csv")


class UiTests(unittest.TestCase):
    def test_fetch_rows_setting_and_failure(self):
        pem, key = _rsa_pem()
        acct = account.Account(user_id="me", password=PW)
        with tempfile.TemporaryDirectory() as d, mock.patch("dpsphoto.account.load", return_value=acct), \
                mock.patch.object(cli, "ROOT", Path(d)):
            api = ui.Api(Path(d))
            self.assertTrue(api.setting({"output_path": "sub"})["ok"])
            with mock.patch.object(dps, "make_session", lambda: FakeSession(pem, key, "portal")):
                code, r = api.dispatch("POST", "/api/fetch", {}, {})
            self.assertEqual((code, r["ok"], r["rows"], r["total"]), (200, True, 2, 4))
            self.assertTrue((Path(d) / "sub" / "dps_photos.csv").is_file())
            _, rows = api.dispatch("GET", "/api/rows", {"q": ["된장"]}, {})
            self.assertEqual([x[0] for x in rows["rows"]], ["1000050"])           # 제품명은 names.json 에서
            self.assertEqual(rows["rows"][0][2], "된장")
            with open(Path(d) / "sub" / "dps_photos.csv", encoding="utf-8-sig") as f:
                self.assertEqual(next(csv.reader(f)), ["SKU", "사진주소"])
            self.assertEqual((r["all_rows"], r["all_cols"]), (3, 6))           # 사진 없는 SKU 까지 · 기본 거르기 '1' 로 SKU 빈 줄은 빠짐
            with open(Path(d) / "sub" / "dps_photos_all.csv", encoding="utf-8-sig") as f:
                allrows = list(csv.reader(f))
            self.assertEqual(allrows[0][:3], ["SKU", "사진주소", "PRDT_NM"])
            self.assertEqual(set(allrows[0]), {"SKU", "사진주소", "PRDT_NM", "RPST_IMG", "BRAND", "MATE_NM"})
            self.assertEqual([x[0] for x in allrows[1:]], ["1000029", "1000043", "1000050"])
            self.assertEqual(api.state()["settings"]["sku_prefix"], "1")
            self.assertFalse(api.setting({"sku_prefix": "1;rm"})["ok"])
            self.assertEqual(api.setting({"sku_prefix": " 2, 9 "})["sku_prefix"], "2,9")
            with mock.patch.object(dps, "make_session", lambda: FakeSession(pem, key, "portal")):
                _, r2 = api.dispatch("POST", "/api/fetch", {}, {})
            self.assertFalse(r2["ok"])                                           # 2·9 로 시작하는 SKU 는 없다
            self.assertIn("SKU 2 또는 9 로 시작하는 것만", r2["error"])
            self.assertTrue(api.setting({"sku_prefix": ""})["ok"])               # 빈칸 = 전부
            with mock.patch.object(dps, "make_session", lambda: FakeSession(pem, key, "portal")):
                _, r3 = api.dispatch("POST", "/api/fetch", {}, {})
            self.assertEqual((r3["rows"], r3["all_rows"]), (2, 4))
            self.assertTrue(api.state()["last"]["all_exists"])
            self.assertEqual(api.state()["last"]["rows"], 2)
            with mock.patch.object(dps, "make_session", lambda: FakeSession(pem, key, "never")):
                _, r = api.dispatch("POST", "/api/fetch", {}, {})
            self.assertFalse(r["ok"])
            self.assertTrue(r["login_ok"] and r["trace"] and r["summary"])
            self.assertNotIn(PW, json.dumps(r, ensure_ascii=False))
            with mock.patch.object(dps, "make_session", lambda: FakeSession(pem, key, "never")):
                _, r = api.dispatch("POST", "/api/fetch", {}, {"cookie": "Cookie: JSESSIONID=good"})
            self.assertTrue(r["ok"])


if __name__ == "__main__":
    unittest.main()


class UpdateTests(unittest.TestCase):
    def test_paths(self):
        self.assertEqual(update.VERSION_PATH, "pc/dpsphoto/dpsphoto/VERSION")
        self.assertEqual(update.REPO, "seyoungjo1/tv-dashboard")
        self.assertEqual(update.to_local("pc/dpsphoto/dpsphoto/dps.py"), "dpsphoto/dps.py")
        self.assertEqual(update.to_local("pc/dpsphoto/dps_photos.bat"), "dps_photos.bat")
        for p in ("pc/dpsphoto/tests/test_dpsphoto.py", "pc/dpsphoto/.gitignore", "pc/tvrelay/cli.py",
                  "pc/dpsphoto/dpsphoto/__pycache__/x.pyc", "dswcal/dswcal/cli.py"):
            self.assertEqual(update.to_local(p), "", p)

    def test_no_token_is_quiet(self):
        with tempfile.TemporaryDirectory() as d:
            lines = []
            self.assertEqual(update.run(root=Path(d), echo=lines.append), 0)
            self.assertIn("token.txt", lines[0])

    def test_cli_update_skips_deps(self):
        with mock.patch.object(cli, "_ensure_deps", side_effect=AssertionError("업데이트 전에 라이브러리 설치를 하면 안 된다")), \
                mock.patch("dpsphoto.update.run", return_value=0) as run:
            self.assertEqual(cli.main(["update", "--check"]), 0)
            run.assert_called_once_with(check_only=True, root=cli.ROOT)


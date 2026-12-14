#!/usr/bin/env python3
"""다른 프로그램에서 TV 로 JSON(또는 허용된 파일)을 올리는 예제 — Firebase 중계, 직원 도구 키 사용.
규격: docs/firebase-relay.md

준비물: Python 3.9+ 와 `pip install cryptography` (그 밖에는 표준 라이브러리만)
쓰는 법:
  python upload_json.py --grants <PC프로그램폴더>/grants.json --tv osan --folder 원가 sd.json 원가/sd.json
    · grants.json  : PC 프로그램이 직원 도구를 발급할 때 만드는 파일 (암호키가 들어 있음 — 다른 곳에 올리지 마세요)
    · --tv         : TV 이름 (PC 프로그램의 TV 이름과 같게)
    · --folder     : 발급해 둔 도구의 폴더 (그 도구는 TV 가 등록을 마친 상태여야 함)
    · 마지막 두 값  : 올릴 내 파일 · TV 에 놓일 경로 (그 폴더 아래, 허용된 형식만)
  끝나면 TV 의 결과(성공 여부)를 찍고, 성공이면 0 으로 끝납니다.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# ── Firebase 프로젝트 (웹 앱 설정값 — 비밀 아님. 접근은 보안 규칙 + 익명 로그인 + 상자 이름으로 막힘) ──
EP = {
    "auth": "https://identitytoolkit.googleapis.com",
    "token": "https://securetoken.googleapis.com",
    "fs": "https://firestore.googleapis.com",
    "db": "https://tv-dash-8fe20-default-rtdb.asia-southeast1.firebasedatabase.app",
    "ns": "",
    "project": "tv-dash-8fe20",
    "key": "AIzaSyBb-aRImF_-Pl537l0f5MZAUJpUROQPZUI",
}
for k in EP:                                   # 시험(에뮬레이터)용으로 바꿀 수 있다: TVRELAY_FB_AUTH, TVRELAY_FB_FS …
    EP[k] = os.environ.get("TVRELAY_FB_" + k.upper()) or EP[k]

CHUNK = 960 * 1024                             # 조각 하나 = Firestore 문서 하나 (문서 한도 1MiB)
AUTH_FILE = Path(__file__).with_name(".upload_json.auth.json")    # 익명 로그인 유지용 (암호키 아님)


# ── 암호 ──
def raw_key(key_b64: str) -> bytes:
    k = base64.urlsafe_b64decode(key_b64 + "=" * (-len(key_b64) % 4))
    assert len(k) == 32, "암호키는 32바이트여야 합니다"
    return k


def box_of(key: bytes) -> str:
    """상자 이름 = base64url(HMAC-SHA256(키, "tvrelay-box-v1")) — '=' 없이 43자"""
    return base64.urlsafe_b64encode(hmac.new(key, b"tvrelay-box-v1", hashlib.sha256).digest()).decode().rstrip("=")


def seal(key: bytes, plain: bytes, aad: str) -> bytes:
    """봉투 = "TVR1" + nonce(12) + AES-256-GCM 암호문 + tag(16)"""
    nonce = os.urandom(12)
    return b"TVR1" + nonce + AESGCM(key).encrypt(nonce, plain, aad.encode())


def unseal(key: bytes, sealed: bytes, aad: str) -> bytes:
    assert sealed[:4] == b"TVR1", "암호 봉투가 아닙니다"
    return AESGCM(key).decrypt(sealed[4:16], sealed[16:], aad.encode())


# ── HTTP ──
def http(method: str, url: str, body=None, headers=None, form: bool = False):
    data = None
    h = dict(headers or {})
    if body is not None:
        data = urllib.parse.urlencode(body).encode() if form else json.dumps(body).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            t = r.read()
            return r.status, (json.loads(t) if t else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:300]


class Fire:
    def __init__(self, box: str):
        self.box = box
        self.tok, self.exp = "", 0.0
        self.root = "projects/%s/databases/(default)/documents" % EP["project"]

    def token(self, force: bool = False) -> str:
        """익명 로그인. 새로고침 토큰을 파일에 두고 다시 쓴다 (매번 새 계정을 만들지 않게)"""
        if self.tok and not force and time.time() < self.exp - 120:
            return self.tok
        saved = AUTH_FILE.read_text().strip() if AUTH_FILE.is_file() else ""
        if saved:
            c, d = http("POST", "%s/v1/token?key=%s" % (EP["token"], EP["key"]),
                        {"grant_type": "refresh_token", "refresh_token": saved}, form=True)
            if c == 200:
                self.tok, self.exp = d["id_token"], time.time() + int(d.get("expires_in", 3600))
                AUTH_FILE.write_text(d.get("refresh_token") or saved)
                return self.tok
        c, d = http("POST", "%s/v1/accounts:signUp?key=%s" % (EP["auth"], EP["key"]), {"returnSecureToken": True})
        if c != 200:
            raise SystemExit("Firebase 익명 로그인 실패 (%s): %s" % (c, d))
        self.tok, self.exp = d["idToken"], time.time() + int(d.get("expiresIn", 3600))
        AUTH_FILE.write_text(d["refreshToken"])
        return self.tok

    def fs(self, method: str, path: str, body=None, ok=(200,)):
        """Firestore REST. 401 → 토큰 새로, 429·5xx → 잠깐 쉬고 다시 (요청은 몇 번 보내도 결과가 같다)"""
        force = False
        for attempt in range(4):
            c, d = http(method, "%s/v1/%s%s" % (EP["fs"], self.root, path), body,
                        {"Authorization": "Bearer " + self.token(force)})
            if c in ok:
                return c, d
            force = c == 401
            if c in (401, 429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(0 if force else 2 ** attempt)
                continue
            raise SystemExit("Firestore 오류 %s %s: %s" % (c, path[-50:], d))

    def bell(self, tv: str, lane: str) -> None:
        """종 울리기: Realtime DB b/<상자>/v/<tv>/<줄> 에 새 값 → TV 가 바로 깨어 목록을 본다"""
        q = {"auth": self.token()}
        if EP["ns"]:
            q["ns"] = EP["ns"]
        url = "%s/b/%s/v/%s/%s.json?%s" % (EP["db"], self.box, tv.replace(".", ","), lane, urllib.parse.urlencode(q))
        c, d = http("PUT", url, "%d-%s" % (time.time() * 1000, secrets.token_hex(3)))
        if c != 200:
            raise SystemExit("Realtime DB 오류 %s: %s" % (c, d))

    def doc(self, coll: str, id_: str) -> str:
        return "/b/%s/%s/%s" % (self.box, coll, id_)

    def put_doc(self, coll: str, id_: str, fields: dict) -> None:
        self.fs("PATCH", self.doc(coll, id_), {"fields": fields})


def now_ms() -> int:
    return int(time.time() * 1000)


def upload(grant: dict, tv: str, local: Path, remote: str, timeout: float = 300) -> dict:
    key = raw_key(grant["key"])
    gid = grant["gid"]
    fire = Fire(box_of(key))
    data = local.read_bytes()
    job_id = "%d-%s" % (now_ms(), secrets.token_hex(6))
    kind = "up/" + gid                                           # AAD 의 kind (직원 도구 줄)

    # 1) 조각: 파일을 960KB 씩 잘라 하나씩 암호화 → b/<상자>/o/<id>
    names = {}
    for i in range(0, max(len(data), 1), CHUNK):
        name = "d%d" % (i // CHUNK)
        oid = "F-" + secrets.token_hex(16)
        fire.put_doc("o", oid, {"d": {"bytesValue": base64.b64encode(seal(key, data[i:i + CHUNK], "%s/%s/%s/%s" % (tv, kind, job_id, name))).decode()},
                                "t": {"integerValue": str(now_ms())}})
        names[name] = oid
    # 2) 작업 설명(manifest) 도 암호화해 조각 "m" 으로
    man = {"v": 1, "id": job_id, "created": now_ms(), "ops": [
        {"op": "put", "path": remote, "chunks": list(names), "size": len(data),
         "sha256": hashlib.sha256(data).hexdigest(), "overwrite": True}]}
    oid = "F-" + secrets.token_hex(16)
    fire.put_doc("o", oid, {"d": {"bytesValue": base64.b64encode(seal(key, json.dumps(man).encode(), "%s/%s/%s/m" % (tv, kind, job_id))).decode()},
                            "t": {"integerValue": str(now_ms())}})
    names["m"] = oid
    # 3) 묶음 b/<상자>/c/<id> = {조각 이름: 조각 id}
    cid = "F-" + secrets.token_hex(16)
    fire.put_doc("c", cid, {"f": {"mapValue": {"fields": {n: {"stringValue": o} for n, o in names.items()}}},
                            "t": {"integerValue": str(now_ms())}, "m": {"stringValue": "up"}})
    # 4) 이름표 relay/<tv>/up/<gid>/<작업 id> → 묶음  (문서 id 는 '/' 를 '~' 로)
    branch = "relay/%s/up/%s/%s" % (tv, gid, job_id)
    fire.put_doc("r", branch.replace("/", "~"), {"n": {"stringValue": branch}, "c": {"stringValue": cid}, "t": {"integerValue": str(now_ms())}})
    # 5) 종
    fire.bell(tv, "up")
    print("보냈습니다: %s → %s (%d바이트, 조각 %d개, 작업 %s)" % (local.name, remote, len(data), len(names) - 1, job_id))

    # 6) 결과 기다리기: relay/<tv>/res/<작업 id> 가 생기면 m 을 풀고, 결과 이름표·묶음·조각을 지운다
    res_branch = "relay/%s/res/%s" % (tv, job_id)
    rdoc = fire.doc("r", res_branch.replace("/", "~"))
    end = time.time() + timeout
    while time.time() < end:
        c, d = fire.fs("GET", rdoc, ok=(200, 404))
        if c == 200:
            rc = d["fields"]["c"]["stringValue"]
            _, cd = fire.fs("GET", fire.doc("c", rc))
            files = {n: v["stringValue"] for n, v in cd["fields"]["f"]["mapValue"]["fields"].items()}
            _, md = fire.fs("GET", fire.doc("o", files["m"]))
            res = json.loads(unseal(key, base64.b64decode(md["fields"]["d"]["bytesValue"]), "%s/res/%s/m" % (tv, job_id)))
            root = fire.root
            writes = [{"delete": root + rdoc}, {"delete": root + fire.doc("c", rc)}] + [{"delete": root + fire.doc("o", o)} for o in files.values()]
            fire.fs("POST", ":commit", {"writes": writes})
            fire.bell(tv, "res")
            return res
        time.sleep(3)
    raise SystemExit("시간 안에 TV 결과가 없습니다 — TV 가 켜져 있고 앱이 1.12.0 이상인지, 도구가 TV 에 등록됐는지 확인하세요. (작업은 남아 있어 TV 가 켜지면 처리됩니다)")


def main() -> None:
    ap = argparse.ArgumentParser(description="TV 로 파일 올리기 (Firebase 중계, 직원 도구 키)")
    ap.add_argument("--grants", required=True, help="PC 프로그램의 grants.json")
    ap.add_argument("--tv", required=True, help="TV 이름")
    ap.add_argument("--folder", required=True, help="발급한 도구의 폴더 (예: 원가)")
    ap.add_argument("local", help="올릴 내 파일")
    ap.add_argument("remote", help="TV 에 놓일 경로 (예: 원가/sd.json)")
    a = ap.parse_args()
    d = json.loads(Path(a.grants).read_text(encoding="utf-8"))
    tools = (d.get("tvs") or {}).get(a.tv, {}) if d.get("_v") == 2 else d
    g = tools.get(a.folder)
    if not g:
        raise SystemExit("grants.json 에 TV '%s' 의 '%s' 도구가 없습니다 (있는 것: %s)" % (a.tv, a.folder, ", ".join(tools) or "없음"))
    res = upload(g, a.tv, Path(a.local), a.remote)
    for r in res.get("results", []):
        print(("  성공 " if r.get("ok") else "  실패 ") + r.get("path", "") + ("" if r.get("ok") else " — " + str(r.get("error"))))
    sys.exit(0 if res.get("ok") else 1)


if __name__ == "__main__":
    main()

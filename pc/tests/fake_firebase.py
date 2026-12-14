"""테스트용 가짜 Firebase (익명 로그인 · Firestore REST · Realtime DB REST 의 필요한 부분만, 메모리 보관).

실제 서비스와 같은 규칙을 흉내 낸다: 로그인 토큰이 없으면 401, 상자 이름이 43자가 아니면 403,
문서가 1MiB 를 넘으면 400. 브라우저(직원 도구) 시험을 위해 CORS 도 연다.
쓰는 법: fake = FakeFirebase(); fake.env() 를 os.environ 에 넣으면 tvrelay.firebase 가 여기로 붙는다.
"""
from __future__ import annotations

import base64
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

DOC_MAX = 1024 * 1024
ROOT = "projects/demo/databases/(default)/documents"


class FakeFirebase:
    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}            # "b/<box>/o/<id>" → fields
        self.rtdb: dict = {}
        self.tokens: dict[str, str] = {}           # id 토큰 → 사용자
        self.refresh: dict[str, str] = {}
        self.lock = threading.Lock()
        self.reads = self.writes = self.deletes = 0
        self.signups = 0
        self.expire_all = False                    # True 면 모든 토큰을 만료로 (401) — 새로 고침 시험
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server = srv
        self.base = "http://127.0.0.1:%d" % srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

    def env(self) -> dict[str, str]:
        return {"TVRELAY_FIREBASE": "1", "TVRELAY_FB_AUTH": self.base + "/auth", "TVRELAY_FB_TOKEN": self.base + "/token",
                "TVRELAY_FB_FS": self.base + "/fs", "TVRELAY_FB_DB": self.base + "/db", "TVRELAY_FB_PROJECT": "demo",
                "TVRELAY_FB_KEY": "fake-key"}

    def close(self) -> None:
        self.server.shutdown()

    def box_docs(self, box: str) -> list[str]:
        with self.lock:
            return sorted(k for k in self.docs if k.startswith("b/%s/" % box))

    # ── 규칙 ──
    @staticmethod
    def _allowed(path: str) -> bool:
        p = path.split("/")
        if p[0] == "b":
            return len(p) >= 2 and len(p[1]) == 43
        if p[0] == "p":
            return len(p) == 2 and len(p[1]) == 16
        return False

    @staticmethod
    def _size(fields: dict) -> int:
        return len(json.dumps(fields))      # base64 라서 실제보다 크게 잡힌다 — 실제 한도 검사는 bytes 길이로 따로

    def _handler(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, PATCH, PUT, OPTIONS")

            def _send(self, code: int, obj=None):
                data = b"" if obj is None else json.dumps(obj).encode()
                self.send_response(code)
                self._cors()
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_OPTIONS(self):
                self._send(204)

            def _body(self) -> bytes:
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def _user(self, token: str | None) -> str | None:
                if not token or fake.expire_all:
                    return None
                return fake.tokens.get(token)

            def _issue(self) -> dict:
                uid = secrets.token_hex(8)
                tok, ref = "t-" + secrets.token_hex(8), "r-" + secrets.token_hex(8)
                fake.tokens[tok] = uid
                fake.refresh[ref] = uid
                return {"idToken": tok, "refreshToken": ref, "expiresIn": "3600", "localId": uid}

            def handle_one(self, method: str):
                u = urlsplit(self.path)
                path, q = unquote(u.path), parse_qs(u.query)
                body = self._body()
                if path.startswith("/auth/v1/accounts:signUp"):
                    with fake.lock:
                        fake.signups += 1
                        return self._send(200, self._issue())
                if path.startswith("/token/v1/token"):
                    form = parse_qs(body.decode())
                    ref = (form.get("refresh_token") or [""])[0]
                    with fake.lock:
                        if ref not in fake.refresh:
                            return self._send(400, {"error": {"message": "INVALID_REFRESH_TOKEN"}})
                        fake.expire_all = False
                        d = self._issue()
                        return self._send(200, {"id_token": d["idToken"], "refresh_token": d["refreshToken"], "expires_in": "3600"})
                if path.startswith("/db/"):
                    if self._user((q.get("auth") or [None])[0]) is None:
                        return self._send(401, {"error": "Permission denied"})
                    keys = [k for k in path[len("/db/"):].removesuffix(".json").split("/") if k]
                    if len(keys) < 2 or keys[0] != "b" or len(keys[1]) != 43:
                        return self._send(401, {"error": "Permission denied"})
                    with fake.lock:
                        if method == "GET":
                            node = fake.rtdb
                            for k in keys:
                                node = node.get(k) if isinstance(node, dict) else None
                                if node is None:
                                    break
                            return self._send(200, node)
                        if method == "PUT":
                            node = fake.rtdb
                            for k in keys[:-1]:
                                node = node.setdefault(k, {})
                            node[keys[-1]] = json.loads(body)
                            return self._send(200, json.loads(body))
                    return self._send(405, {"error": "method"})
                if path.startswith("/fs/v1/"):
                    auth = self.headers.get("Authorization", "")
                    if self._user(auth[7:] if auth.startswith("Bearer ") else None) is None:
                        return self._send(401, {"error": {"code": 401, "message": "UNAUTHENTICATED"}})
                    rest = path[len("/fs/v1/"):]
                    if not rest.startswith(ROOT):
                        return self._send(404, {"error": {"message": "project"}})
                    rest = rest[len(ROOT):].lstrip("/")
                    with fake.lock:
                        if rest == ":commit" or rest.endswith(":commit"):
                            writes = json.loads(body).get("writes", [])
                            for w in writes:                      # 한 번에(모두 되거나 모두 안 되거나) — 먼저 검사
                                name = (w.get("delete") or w.get("update", {}).get("name", "")).split("/documents/", 1)[-1]
                                if not fake._allowed(name):
                                    return self._send(403, {"error": {"message": "PERMISSION_DENIED"}})
                                if "update" in w:
                                    f = w["update"].get("fields", {})
                                    raw = sum(len(base64.b64decode(v["bytesValue"])) for v in f.values() if "bytesValue" in v)
                                    if raw + 200 > DOC_MAX:
                                        return self._send(400, {"error": {"code": 400, "message": "Document exceeds maximum size"}})
                                    if name.startswith("p/") and name in fake.docs:
                                        return self._send(403, {"error": {"message": "PERMISSION_DENIED (update)"}})
                            for w in writes:
                                if "delete" in w:
                                    fake.docs.pop(w["delete"].split("/documents/", 1)[1], None)
                                    fake.deletes += 1
                                else:
                                    fake.docs[w["update"]["name"].split("/documents/", 1)[1]] = w["update"].get("fields", {})
                                    fake.writes += 1
                            return self._send(200, {"writeResults": []})
                        if rest.endswith(":runQuery"):
                            parent = rest[:-len(":runQuery")]
                            if not fake._allowed(parent):
                                return self._send(403, {"error": {"message": "PERMISSION_DENIED"}})
                            return self._send(200, fake._run(parent, json.loads(body)["structuredQuery"]))
                        if not fake._allowed(rest):
                            return self._send(403, {"error": {"message": "PERMISSION_DENIED"}})
                        if method == "GET":
                            fake.reads += 1
                            d = fake.docs.get(rest)
                            if d is None:
                                return self._send(404, {"error": {"code": 404, "message": "NOT_FOUND"}})
                            return self._send(200, {"name": ROOT + "/" + rest, "fields": d})
                        if method == "PATCH":
                            fields = json.loads(body).get("fields", {})
                            raw = sum(len(base64.b64decode(v["bytesValue"])) for v in fields.values() if "bytesValue" in v)
                            if raw + 200 > DOC_MAX:
                                return self._send(400, {"error": {"code": 400, "message": "Document exceeds maximum size"}})
                            if rest.startswith("p/") and rest in fake.docs:
                                return self._send(403, {"error": {"message": "PERMISSION_DENIED (update)"}})
                            fake.docs[rest] = fields
                            fake.writes += 1
                            return self._send(200, {"name": ROOT + "/" + rest, "fields": fields})
                        if method == "DELETE":
                            fake.docs.pop(rest, None)
                            fake.deletes += 1
                            return self._send(200, {})
                return self._send(404, {"error": {"message": "unknown " + path}})

            def do_GET(self):
                self.handle_one("GET")

            def do_POST(self):
                self.handle_one("POST")

            def do_PATCH(self):
                self.handle_one("PATCH")

            def do_PUT(self):
                self.handle_one("PUT")

            def do_DELETE(self):
                self.handle_one("DELETE")

        return H

    @staticmethod
    def _val(v: dict):
        if "stringValue" in v:
            return v["stringValue"]
        if "integerValue" in v:
            return int(v["integerValue"])
        return None

    def _run(self, parent: str, q: dict) -> list:
        coll = q["from"][0]["collectionId"]
        pre = parent + "/" + coll + "/"
        rows = [(k, d) for k, d in self.docs.items() if k.startswith(pre) and "/" not in k[len(pre):]]

        def ok(f: dict, d: dict) -> bool:
            if "compositeFilter" in f:
                return all(ok(x, d) for x in f["compositeFilter"]["filters"])
            ff = f["fieldFilter"]
            a = self._val(d.get(ff["field"]["fieldPath"], {}))
            b = self._val(ff["value"])
            if a is None:
                return False
            return {"EQUAL": a == b, "LESS_THAN": a < b, "GREATER_THAN_OR_EQUAL": a >= b}[ff["op"]]

        if q.get("where"):
            rows = [(k, d) for k, d in rows if ok(q["where"], d)]
        for o in q.get("orderBy", []):
            rows.sort(key=lambda r: self._val(r[1].get(o["field"]["fieldPath"], {})) or "")
        if q.get("limit"):
            rows = rows[:q["limit"]]
        self.reads += max(1, len(rows))
        if not rows:
            return [{"readTime": "now"}]
        return [{"document": {"name": ROOT + "/" + k, "fields": d}, "readTime": "now"} for k, d in rows]


if __name__ == "__main__":          # CI: 안드로이드 단위 시험용으로 띄운다 — 주소를 한 줄 찍고 계속 돈다
    import sys
    f = FakeFirebase()
    print(f.base, flush=True)
    if len(sys.argv) > 1:
        open(sys.argv[1], "w").write(f.base)
    threading.Event().wait()

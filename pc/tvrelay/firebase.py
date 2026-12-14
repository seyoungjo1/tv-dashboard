"""Firebase 중계 (1.12.0~) — TV 앱의 relay/FireStore.kt 와 짝. 규격: docs/firebase-relay.md

GitHub 중계(github.GitHub)와 **같은 함수**를 제공한다 → relay.Relay 의 보내기·받기·취소 로직은 그대로 쓰고 저장소만 바뀐다.

  Firestore  b/<상자>/o/<id>   조각 하나 {d: 암호화된 내용(bytes ≤ 1MB), t: 만든 시각 ms}
             b/<상자>/c/<id>   묶음 하나 {f: {조각 이름: 조각 id}, t, m}            (GitHub 의 커밋)
             b/<상자>/r/<id>   이름표    {n: "relay/<tv>/job/<작업 id>", c: 묶음 id, t}  (GitHub 의 브랜치)
             p/<연결 id>       연결 코드로 처음 연결할 때만 {d, t}
  Realtime   b/<상자>/v/<tv>/<줄>   그 줄(job·get·res·state·up)의 이름표가 바뀔 때마다 새 값 — 목록을 다시 볼지 정하는 종
상자 = base64url(HMAC-SHA256(암호키 32바이트, "tvrelay-box-v1")) 43자. 키가 있는 PC·TV 만 안다.
이름표를 지우면 그 묶음·조각도 함께 지운다 (Firebase 에서 지운 것은 남지 않는다 — GitHub 과 다름).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import secrets
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from .crypto import decode_key
from .github import GitHubError

# 프로젝트 설정 (웹 앱 설정값 — 비밀이 아니다. 접근은 Firebase 보안 규칙 + 익명 로그인 + 상자 이름으로 막는다)
API_KEY = "AIzaSyBb-aRImF_-Pl537l0f5MZAUJpUROQPZUI"
PROJECT = "tv-dash-8fe20"
DB_URL = "https://tv-dash-8fe20-default-rtdb.asia-southeast1.firebasedatabase.app"

BOX_INFO = b"tvrelay-box-v1"
# 조각 하나 = Firestore 문서 하나 (문서 한도 1MiB). 암호 봉투(32바이트)·필드 이름을 넣어도 넘지 않게
CHUNK_MAX = 1_000_000


def box_of(key_b64: str) -> str:
    """암호키 → 상자 이름 (43자)"""
    return base64.urlsafe_b64encode(hmac.new(decode_key(key_b64), BOX_INFO, hashlib.sha256).digest()).decode().rstrip("=")


def enabled() -> bool:
    return os.environ.get("TVRELAY_FIREBASE", "1") != "0"


def _endpoints() -> dict[str, str]:
    """시험(에뮬레이터)용으로 주소를 바꿀 수 있다 — TVRELAY_FB_AUTH · TVRELAY_FB_FS · TVRELAY_FB_DB · TVRELAY_FB_NS"""
    e = os.environ
    return {
        "auth": e.get("TVRELAY_FB_AUTH") or "https://identitytoolkit.googleapis.com",
        "token": e.get("TVRELAY_FB_TOKEN") or "https://securetoken.googleapis.com",
        "fs": e.get("TVRELAY_FB_FS") or "https://firestore.googleapis.com",
        "db": e.get("TVRELAY_FB_DB") or DB_URL,
        "ns": e.get("TVRELAY_FB_NS") or "",
        "project": e.get("TVRELAY_FB_PROJECT") or PROJECT,
        "key": e.get("TVRELAY_FB_KEY") or API_KEY,
    }


class FireError(GitHubError):
    """GitHubError 와 같은 꼴 — 화면·재시도 코드가 그대로 동작하게"""


class _Http:
    """주소(호스트)마다 연결을 다시 쓰는 HTTPS 클라이언트 (스레드마다 따로). 매번 새로 연결하면 Realtime DB 사용량(접속 비용)이 커진다."""

    def __init__(self, timeout: float = 60):
        self.timeout = timeout
        self._local = threading.local()

    def _conn(self, scheme: str, host: str) -> http.client.HTTPConnection:
        pool = getattr(self._local, "pool", None)
        if pool is None:
            pool = self._local.pool = {}
        k = scheme + "://" + host
        c = pool.get(k)
        if c is None:
            if scheme == "https":
                from .net import ssl_context
                c = http.client.HTTPSConnection(host, timeout=self.timeout, context=ssl_context())
            else:
                c = http.client.HTTPConnection(host, timeout=self.timeout)
            pool[k] = c
        return c

    def _drop(self, scheme: str, host: str) -> None:
        pool = getattr(self._local, "pool", {})
        c = pool.pop(scheme + "://" + host, None)
        if c is not None:
            try:
                c.close()
            except Exception:
                pass

    def call(self, method: str, url: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, bytes]:
        u = urllib.parse.urlsplit(url)
        path = u.path + ("?" + u.query if u.query else "")
        h = {"User-Agent": "tvrelay-pc", **(headers or {})}
        if body is not None:
            h.setdefault("Content-Type", "application/json")
        last: Exception | None = None
        for attempt in range(2):                       # 서버가 닫아 둔 연결을 다시 쓰려다 실패하면 새 연결로 한 번 더
            c = self._conn(u.scheme, u.netloc)
            try:
                c.request(method, path, body=body, headers=h)
                r = c.getresponse()
                data = r.read()
                if r.getheader("Connection", "").lower() == "close":
                    self._drop(u.scheme, u.netloc)
                return r.status, data
            except (http.client.HTTPException, OSError) as e:
                self._drop(u.scheme, u.netloc)
                last = e
        from .net import explain
        raise FireError(0, "Firebase 에 연결할 수 없습니다: %s" % explain(last if last else Exception("?")))


class _Auth:
    """익명 로그인 토큰 (1시간짜리). 새로 고침 토큰은 out/fb-auth.json 에 두고 다시 쓴다 (실행할 때마다 익명 사용자를 새로 만들지 않게)."""

    def __init__(self, http_: _Http, ep: dict[str, str], store: Path | None):
        self.http = http_
        self.ep = ep
        self.store = store
        self.lock = threading.Lock()
        self.id_token = ""
        self.exp = 0.0
        self.refresh = ""
        if store is not None:
            try:
                d = json.loads(store.read_text(encoding="utf-8"))
                if d.get("project") == ep["project"]:
                    self.refresh = d.get("refresh", "")
            except (OSError, ValueError):
                pass

    def _save(self) -> None:
        if self.store is None:
            return
        try:
            self.store.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.store.with_suffix(".tmp")
            tmp.write_text(json.dumps({"project": self.ep["project"], "refresh": self.refresh}), encoding="utf-8")
            os.replace(tmp, self.store)
        except OSError:
            pass

    def token(self, force: bool = False) -> str:
        with self.lock:
            if not force and self.id_token and time.time() < self.exp - 120:
                return self.id_token
            if self.refresh:
                code, data = self.http.call(
                    "POST", "%s/v1/token?key=%s" % (self.ep["token"], self.ep["key"]),
                    urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": self.refresh}).encode(),
                    {"Content-Type": "application/x-www-form-urlencoded"})
                if code == 200:
                    d = json.loads(data)
                    self.id_token, self.refresh = d["id_token"], d.get("refresh_token", self.refresh)
                    self.exp = time.time() + int(d.get("expires_in", 3600))
                    self._save()
                    return self.id_token
                self.refresh = ""                    # 지워진 익명 사용자 등 — 새로 로그인
            code, data = self.http.call("POST", "%s/v1/accounts:signUp?key=%s" % (self.ep["auth"], self.ep["key"]),
                                        json.dumps({"returnSecureToken": True}).encode())
            if code != 200:
                raise FireError(code, "Firebase 익명 로그인 실패 (%d) — 콘솔에서 Authentication → 익명 로그인을 켰는지 확인하세요. %s"
                                % (code, _msg(data)))
            d = json.loads(data)
            self.id_token, self.refresh = d["idToken"], d["refreshToken"]
            self.exp = time.time() + int(d.get("expiresIn", 3600))
            self._save()
            return self.id_token


def _msg(data: bytes) -> str:
    try:
        d = json.loads(data)
        if isinstance(d, list) and d:
            d = d[0]
        e = d.get("error", d)
        return str(e.get("message", e) if isinstance(e, dict) else e)[:200]
    except Exception:
        return data[:120].decode("utf-8", "replace")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _new_id() -> str:
    return "F-" + secrets.token_hex(16)


def _rid(branch: str) -> str:
    return branch.replace("/", "~")


def _lane(branch: str) -> tuple[str, str] | None:
    """relay/<tv>/<줄>/… → (tv 키, 줄). 종(Realtime DB) 경로에 쓸 수 없는 '.' 은 ',' 로"""
    p = branch.split("/")
    if len(p) >= 3 and p[0] == "relay" and p[1] not in ("", "pair") and p[2]:
        return p[1].replace(".", ","), p[2]
    return None


_SHARED: dict[tuple[str, str], "_Shared"] = {}
_SHARED_LOCK = threading.Lock()


class _Shared:
    """같은 Firebase 프로젝트를 쓰는 상자들이 나눠 쓰는 연결·로그인"""

    def __init__(self, ep: dict[str, str], store: Path | None):
        self.http = _Http()
        self.auth = _Auth(self.http, ep, store)


def _shared(ep: dict[str, str], store: Path | None) -> _Shared:
    k = (ep["fs"] + "|" + ep["db"] + "|" + ep["project"], str(store))
    with _SHARED_LOCK:
        s = _SHARED.get(k)
        if s is None:
            s = _SHARED[k] = _Shared(ep, store)
        return s


class Fire:
    """한 상자(암호키 하나)의 Firebase 중계. github.GitHub 와 같은 함수 이름."""

    repo = "firebase"

    def __init__(self, key_b64: str, auth_store: Path | None = None, box: str | None = None):
        self.ep = _endpoints()
        self.box = box or box_of(key_b64)
        sh = _shared(self.ep, auth_store)
        self.http, self.auth = sh.http, sh.auth
        self._doc_root = "projects/%s/databases/(default)/documents" % self.ep["project"]
        self._vcache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._mcache: dict[str, tuple[str, list[tuple[str, str]]]] = {}
        self._lock = threading.Lock()

    # ── 낮은 단계 ──
    def _fs(self, method: str, path: str, body: Any = None, ok: tuple[int, ...] = (200,)) -> tuple[int, Any]:
        """Firestore REST. 다시 보내도 같은 결과인 요청만 쓰므로(이름을 PC 가 정함) 잠깐 거절·끊김은 1·2·4초 쉬고 다시."""
        url = "%s/v1/%s%s" % (self.ep["fs"], self._doc_root, path)
        data = json.dumps(body).encode() if body is not None else None
        wait = 1.0
        force = False
        for attempt in range(4):
            tok = self.auth.token(force=force)
            force = False
            try:
                code, out = self.http.call(method, url, data, {"Authorization": "Bearer " + tok})
            except FireError:
                if attempt == 3:
                    raise
                time.sleep(wait); wait *= 2
                continue
            if code in ok:
                return code, (json.loads(out) if out else None)
            if code == 401 and attempt < 3:           # 토큰 만료 — 새로 받아 다시
                force = True
                continue
            if code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(wait); wait *= 2
                continue
            if code == 403:
                raise FireError(403, "Firebase 가 거절했습니다 (403) — 보안 규칙을 확인하세요. %s" % _msg(out))
            raise FireError(code, "Firebase 오류 %d %s [%s %s]" % (code, _msg(out), method, path.split("?")[0][-40:]))
        raise FireError(0, "Firebase 응답 없음")

    def _db(self, method: str, path: str, body: Any = None) -> Any:
        q = {"auth": self.auth.token()}
        if self.ep["ns"]:
            q["ns"] = self.ep["ns"]
        url = "%s/b/%s/%s.json?%s" % (self.ep["db"].rstrip("/"), self.box, path, urllib.parse.urlencode(q))
        wait = 1.0
        for attempt in range(4):
            try:
                code, out = self.http.call(method, url, json.dumps(body).encode() if body is not None else None)
            except FireError:
                if attempt == 3:
                    raise
                time.sleep(wait); wait *= 2
                continue
            if code == 200:
                return json.loads(out) if out else None
            if code == 401 and attempt < 3:
                q["auth"] = self.auth.token(force=True)
                url = url.split("?")[0] + "?" + urllib.parse.urlencode(q)
                continue
            if code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(wait); wait *= 2
                continue
            raise FireError(code, "Firebase(Realtime) 오류 %d %s" % (code, _msg(out)))
        raise FireError(0, "Firebase 응답 없음")

    def _doc(self, coll: str, id_: str) -> str:
        return "/b/%s/%s/%s" % (self.box, coll, id_)

    def _get(self, coll: str, id_: str) -> dict[str, Any] | None:
        code, d = self._fs("GET", self._doc(coll, id_), ok=(200, 404))
        return d.get("fields", {}) if code == 200 and d else None

    def _put(self, coll: str, id_: str, fields: dict[str, Any]) -> None:
        self._fs("PATCH", self._doc(coll, id_), {"fields": fields})

    def _delete_docs(self, names: list[str]) -> None:
        """문서 여러 개를 한 번에 지운다 (한 번에 500개까지)"""
        for i in range(0, len(names), 400):
            writes = [{"delete": "%s%s" % (self._doc_root, n)} for n in names[i:i + 400]]
            self._fs("POST", ":commit", {"writes": writes})

    def _bump(self, branch: str) -> None:
        lane = _lane(branch)
        if lane is None:
            return
        self._db("PUT", "v/%s/%s" % lane, "%d-%s" % (_now_ms(), secrets.token_hex(3)))
        with self._lock:
            self._vcache.pop(lane[0], None)

    def _versions(self, tvk: str, max_age: float = 1.5) -> dict[str, Any]:
        with self._lock:
            c = self._vcache.get(tvk)
            if c and time.time() - c[0] < max_age:
                return c[1]
        v = self._db("GET", "v/%s" % tvk) or {}
        if not isinstance(v, dict):
            v = {}
        with self._lock:
            self._vcache[tvk] = (time.time(), v)
        return v

    def progress(self, tv: str, max_age: float = 1.5) -> dict[str, tuple[int, int]]:
        """TV 가 결과(내려받기 파일)를 올리는 중인 진행 {작업 id: (올린 바이트, 전체)} — Realtime DB b/<상자>/g/<tv> (TV 1.12.1~)"""
        key = "g:" + tv
        with self._lock:
            c = self._vcache.get(key)
            if c and time.time() - c[0] < max_age:
                return c[1]
        out: dict[str, tuple[int, int]] = {}
        try:
            d = self._db("GET", "g/%s" % tv.replace(".", ",")) or {}
            for k, v in (d.items() if isinstance(d, dict) else []):
                try:
                    a, b = str(v).split("/", 1)
                    out[k] = (int(a), int(b))
                except ValueError:
                    pass
        except FireError:
            pass
        with self._lock:
            self._vcache[key] = (time.time(), out)
        return out

    def _query_refs(self, prefix: str, field: str = "n", eq: str | None = None, limit: int = 0) -> list[dict[str, Any]]:
        if eq is not None:
            where = {"fieldFilter": {"field": {"fieldPath": field}, "op": "EQUAL", "value": {"stringValue": eq}}}
            q: dict[str, Any] = {"from": [{"collectionId": "r"}], "where": where}
        else:
            where = {"compositeFilter": {"op": "AND", "filters": [
                {"fieldFilter": {"field": {"fieldPath": "n"}, "op": "GREATER_THAN_OR_EQUAL", "value": {"stringValue": prefix}}},
                {"fieldFilter": {"field": {"fieldPath": "n"}, "op": "LESS_THAN", "value": {"stringValue": prefix + ""}}}]}}
            q = {"from": [{"collectionId": "r"}], "where": where, "orderBy": [{"field": {"fieldPath": "n"}}]}
        if limit:
            q["limit"] = limit
        _, out = self._fs("POST", "/b/%s:runQuery" % self.box, {"structuredQuery": q})
        return [x["document"].get("fields", {}) for x in (out or []) if x.get("document")]

    # ── 읽기 (github.GitHub 와 같은 이름) ──
    def ref_sha(self, branch: str) -> str | None:
        """이름표가 가리키는 묶음 id. 그 줄의 목록(종이 그대로면 다시 읽지 않음)에서 찾는다 — 결과를 3초마다 확인해도
        Firestore 읽기 횟수를 쓰지 않게 (종 확인은 Realtime DB 읽기 하나)"""
        lane = _lane(branch)
        if lane is not None:
            p = branch.split("/")
            pre = "/".join(p[:3]) + ("/" if len(p) > 3 else "")   # finished()·pending() 과 같은 목록을 같이 쓴다
            return dict(self.matching(pre)).get(branch)
        f = self._get("r", _rid(branch))
        return f["c"]["stringValue"] if f and "c" in f else None

    def ref_sha_fresh(self, branch: str) -> str | None:
        f = self._get("r", _rid(branch))
        return f["c"]["stringValue"] if f and "c" in f else None

    def matching(self, prefix: str) -> list[tuple[str, str]]:
        lane = _lane(prefix)
        ver = None
        if lane is not None:
            ver = str(self._versions(lane[0]).get(lane[1], "0"))
            with self._lock:
                c = self._mcache.get(prefix)
            if c and c[0] == ver:
                return list(c[1])                       # 종이 그대로 — 목록을 다시 읽지 않는다 (Firestore 읽기 횟수 아낌)
        out = [(d["n"]["stringValue"], d["c"]["stringValue"]) for d in self._query_refs(prefix) if "n" in d and "c" in d]
        out = [o for o in out if o[0].startswith(prefix)]
        if ver is not None:
            with self._lock:
                self._mcache[prefix] = (ver, out)
        return out

    def commit_files(self, sha: str) -> dict[str, str]:
        f = self._get("c", sha)
        if f is None:
            raise FireError(404, "Firebase: 묶음 %s 가 없습니다 (이미 지워짐)" % sha)
        return {k: v["stringValue"] for k, v in (f.get("f", {}).get("mapValue", {}).get("fields", {}) or {}).items()}

    def commit_time(self, sha: str) -> float | None:
        f = self._get("c", sha)
        return int(f["t"]["integerValue"]) / 1000 if f and "t" in f else None

    def blob(self, sha: str) -> bytes:
        f = self._get("o", sha)
        if f is None or "d" not in f:
            raise FireError(404, "Firebase: 조각 %s 가 없습니다 (이미 지워짐)" % sha)
        return base64.b64decode(f["d"]["bytesValue"])

    # ── 쓰기 ──
    def create_blob(self, data: bytes) -> str:
        if len(data) > CHUNK_MAX + 64:
            raise ValueError("조각이 너무 큽니다 (%d 바이트, Firestore 문서 한도 1MB)" % len(data))
        id_ = _new_id()
        self._put("o", id_, {"d": {"bytesValue": base64.b64encode(data).decode("ascii")}, "t": {"integerValue": str(_now_ms())}})
        return id_

    def create_orphan_commit(self, files: dict[str, bytes], message: str) -> str:
        return self.create_orphan_commit_of_blobs({n: self.create_blob(d) for n, d in files.items()}, message)

    def create_orphan_commit_of_blobs(self, blobs: dict[str, str], message: str) -> str:
        id_ = _new_id()
        self._put("c", id_, {"f": {"mapValue": {"fields": {n: {"stringValue": s} for n, s in blobs.items()}}},
                             "t": {"integerValue": str(_now_ms())}, "m": {"stringValue": message[:200]}})
        return id_

    def create_branch(self, branch: str, sha: str) -> None:
        old = self.ref_sha_fresh(branch)
        self._put("r", _rid(branch), {"n": {"stringValue": branch}, "c": {"stringValue": sha}, "t": {"integerValue": str(_now_ms())}})
        self._bump(branch)
        if old and old != sha:
            self._collect(old)

    replace_branch = create_branch

    def delete_branch(self, branch: str) -> None:
        old = self.ref_sha_fresh(branch)
        if old is None:
            return
        self._fs("DELETE", self._doc("r", _rid(branch)))
        self._bump(branch)
        self._collect(old)

    def _collect(self, sha: str) -> None:
        """이름표가 없어진 묶음과 그 조각들을 지운다 (다른 이름표가 같은 묶음을 가리키면 남긴다)"""
        try:
            if self._query_refs("", field="c", eq=sha, limit=1):
                return
            f = self._get("c", sha)
            names = [self._doc("o", s) for s in (self.commit_files(sha).values() if f else [])]
            self._delete_docs(names + [self._doc("c", sha)])
        except FireError:
            pass                                         # 남은 것은 PC 의 청소(sweep)가 하루 뒤 지운다

    def repo_info(self) -> dict[str, Any]:
        self._versions("_", 0)                          # 로그인 + Realtime DB 읽기 확인
        self._fs("GET", self._doc("r", "_check"), ok=(200, 404))
        return {"name": "firebase", "box": self.box[:6] + "…"}

    # ── 청소: 이름표 없이 남은 묶음·조각 (보내다 끊긴 것) ──
    def sweep_orphans(self, max_age: float = 24 * 3600, now: float | None = None) -> int:
        cut = int(((now or time.time()) - max_age) * 1000)
        n = 0
        for coll in ("c", "o"):
            q = {"from": [{"collectionId": coll}], "where": {"fieldFilter": {"field": {"fieldPath": "t"}, "op": "LESS_THAN",
                                                                                "value": {"integerValue": str(cut)}}},
                 "select": {"fields": [{"fieldPath": "t"}]}, "limit": 400}
            _, out = self._fs("POST", "/b/%s:runQuery" % self.box, {"structuredQuery": q})
            docs = [x["document"]["name"] for x in (out or []) if x.get("document")]
            if coll == "c":                              # 아직 이름표가 가리키는 묶음은 남긴다
                live = {d["c"]["stringValue"] for d in self._query_refs("relay") if "c" in d}
                docs = [d for d in docs if d.rsplit("/", 1)[-1] not in live]
            else:
                live_c = {d["c"]["stringValue"] for d in self._query_refs("relay") if "c" in d}
                keep: set[str] = set()
                for c in live_c:
                    try:
                        keep |= set(self.commit_files(c).values())
                    except FireError:
                        pass
                docs = [d for d in docs if d.rsplit("/", 1)[-1] not in keep]
            if docs:
                self._delete_docs([d[len(self._doc_root):] for d in docs])
                n += len(docs)
        return n

    # ── 연결 코드 (relay.pair 와 짝) ──
    def pair_put(self, pid: str, sealed: bytes) -> None:
        url = "/p/%s" % pid
        self._fs("DELETE", url)
        self._fs("PATCH", url, {"fields": {"d": {"bytesValue": base64.b64encode(sealed).decode()}, "t": {"integerValue": str(_now_ms())}}})

    def pair_exists(self, pid: str) -> bool:
        code, _ = self._fs("GET", "/p/%s" % pid, ok=(200, 404))
        return code == 200

    def pair_get(self, pid: str) -> bytes | None:
        code, d = self._fs("GET", "/p/%s" % pid, ok=(200, 404))
        if code != 200 or not d:
            return None
        return base64.b64decode(d["fields"]["d"]["bytesValue"])

    def pair_delete(self, pid: str) -> None:
        self._fs("DELETE", "/p/%s" % pid)


class Dual:
    """옮겨 가는 동안: 새로 쓰는 것은 primary 로, 읽기·지우기는 두 곳 모두에서.
    Firebase 의 묶음·조각 id 는 'F-' 로 시작하므로(GitHub SHA 에는 '-' 가 없다) 어느 쪽 것인지 id 로 안다."""

    def __init__(self, primary: Any, secondary: Any):
        self.primary, self.secondary = primary, secondary
        self.fire = primary if isinstance(primary, Fire) else secondary
        self.github = secondary if self.fire is primary else primary

    def __getattr__(self, name: str) -> Any:            # repo · token · repo_info 등 그 밖의 것은 GitHub 것
        return getattr(self.github, name)

    def _by(self, sha: str) -> Any:
        return self.fire if str(sha).startswith("F-") else self.github

    def ref_sha(self, branch: str) -> str | None:
        r = self.primary.ref_sha(branch)
        if r is None:
            try:
                r = self.secondary.ref_sha(branch)
            except GitHubError:
                r = None
        return r

    def matching(self, prefix: str) -> list[tuple[str, str]]:
        out = dict(self.primary.matching(prefix))
        try:
            for b, s in self.secondary.matching(prefix):
                out.setdefault(b, s)
        except GitHubError:
            pass
        return sorted(out.items())

    def commit_files(self, sha: str) -> dict[str, str]:
        return self._by(sha).commit_files(sha)

    def commit_time(self, sha: str) -> float | None:
        s = self._by(sha)
        return s.commit_time(sha) if hasattr(s, "commit_time") else None

    def blob(self, sha: str) -> bytes:
        return self._by(sha).blob(sha)

    def create_blob(self, data: bytes) -> str:
        return self.primary.create_blob(data)

    def create_orphan_commit(self, files: dict[str, bytes], message: str) -> str:
        return self.primary.create_orphan_commit(files, message)

    def create_orphan_commit_of_blobs(self, blobs: dict[str, str], message: str) -> str:
        return self._by(next(iter(blobs.values()), "")).create_orphan_commit_of_blobs(blobs, message) if blobs \
            else self.primary.create_orphan_commit_of_blobs(blobs, message)

    def create_branch(self, branch: str, sha: str) -> None:
        self._by(sha).create_branch(branch, sha)

    def delete_branch(self, branch: str) -> None:
        for s in (self.primary, self.secondary):
            try:
                s.delete_branch(branch)
            except GitHubError:
                if s is self.primary:
                    raise

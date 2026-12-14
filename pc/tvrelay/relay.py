"""중계 프로토콜 (PC 쪽) — TV 앱의 relay/RelayClient.kt 와 짝. 저장소는 1.12.0 부터 Firebase(firebase.Fire),
TV 가 아직 1.11 이하이면 GitHub 레포(github.GitHub). 아래 '브랜치' 는 두 저장소에서 같은 뜻이다 (Firebase 에서는 이름표 문서).

  relay/<tv>/job/<id>  PC → TV   m = 암호화된 작업 목록, d0,d1… = 암호화된 파일 조각(8MB)
  relay/<tv>/res/<id>  TV → PC   m = 암호화된 결과,     d0…   = 내려받기 파일 조각
  relay/<tv>/state     TV → PC   m = 암호화된 상태(파일 목록·설정·버전·시각)
작업 하나 = 부모 없는 커밋 하나. TV 가 반영하면 job 브랜치를, PC 가 결과를 읽으면 res 브랜치를 지운다.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .config import RelayConfig
from .crypto import Box, aad
from . import firebase
from .github import API, GitHub

# 조각 하나 = 요청 하나 · Firestore 문서 하나(문서 한도 1MiB) → 960KB (암호 봉투를 붙여도 한도 안)
CHUNK = 960 * 1024

_ON_FIRE: dict[tuple[str, str], tuple[float, bool]] = {}


def _github(cfg: RelayConfig) -> GitHub:
    return GitHub(cfg.repo, cfg.token, base=os.environ.get("TVRELAY_GITHUB_API") or API)


def _fire(key: str) -> "firebase.Fire":
    from .config import ROOT
    return firebase.Fire(key, auth_store=ROOT / "out" / "fb-auth.json")


def tv_on_fire(fire: "firebase.Fire", tv: str) -> bool:
    """TV 앱이 Firebase 를 쓰는가 (1.12.0 이상은 상태를 Firebase 에 올린다). 맞으면 30분, 아니면 2분 기억"""
    k = (fire.box, tv)
    c = _ON_FIRE.get(k)
    if c and time.time() - c[0] < (1800 if c[1] else 120):
        return c[1]
    try:
        on = fire.ref_sha("relay/%s/state" % tv) is not None
    except Exception:
        on = False                       # Firebase 에 닿지 않으면 GitHub 로 (예전처럼)
    _ON_FIRE[k] = (time.time(), on)
    return on


def store_name(gh: Any) -> str:
    """지금 먼저 쓰는 길 — 화면 표시용 ("Firebase" · "GitHub")"""
    p = gh.primary if isinstance(gh, firebase.Dual) else gh
    return "Firebase" if isinstance(p, firebase.Fire) else "GitHub"


def make_store(cfg: RelayConfig):
    """이 TV 로 보낼 저장소. Firebase 를 쓰는 TV 면 Firebase 가 먼저, 아니면 GitHub 가 먼저 (읽기·지우기는 둘 다 본다)."""
    github = _github(cfg) if cfg.token.strip() and not cfg.bt_only else None
    if not firebase.enabled():
        if github is None:
            raise ValueError("GitHub 토큰이 없고 Firebase 도 꺼져 있습니다")
        return github
    fire = _fire(cfg.key)
    if github is None:
        return fire
    return firebase.Dual(fire, github) if tv_on_fire(fire, cfg.tv) else firebase.Dual(github, fire)


def new_id() -> str:
    return "%d-%s" % (int(time.time() * 1000), secrets.token_hex(6))


class Job:
    """작업 묶음 만들기: ops 와 암호화 전 파일 조각을 모은다."""

    def __init__(self) -> None:
        self.ops: list[dict[str, Any]] = []
        self.chunks: list[bytes] = []

    def _add_data(self, data: bytes) -> tuple[list[str], str]:
        names = []
        for i in range(0, len(data), CHUNK):
            names.append("d%d" % len(self.chunks))
            self.chunks.append(data[i:i + CHUNK])
        return names, hashlib.sha256(data).hexdigest()

    def put(self, remote: str, data: bytes, overwrite: bool = True) -> "Job":
        names, sha = self._add_data(data)
        self.ops.append({"op": "put", "path": remote, "chunks": names, "size": len(data), "sha256": sha, "overwrite": overwrite})
        return self

    def apk(self, data: bytes) -> "Job":
        names, sha = self._add_data(data)
        self.ops.append({"op": "apk", "chunks": names, "size": len(data), "sha256": sha})
        return self

    def op(self, name: str, **kw: Any) -> "Job":
        self.ops.append({"op": name, **kw})
        return self

    @property
    def size(self) -> int:
        return sum(len(c) for c in self.chunks)


class Cancelled(Exception):
    """[업로드 초기화]를 누른 뒤에 끝나려던 보내기 — 우편함에 넣지 않고 그만둔다"""


LANES = ("job", "get")                # 업로드·삭제 줄 · 받기 줄(읽기만 — TV 가 파일을 GitHub 에 올리는 느린 일)


class Relay:
    def __init__(self, cfg: RelayConfig, gh: GitHub | None = None):
        self.cfg = cfg
        self.tv = cfg.tv
        self.gh = gh or make_store(cfg)
        self.box = Box(cfg.key)
        self._state: tuple[str, dict[str, Any]] | None = None   # (상태 커밋 sha, 내용) — 같으면 다시 받지 않는다
        self._res: tuple[float, set[str]] | None = None          # (확인 시각, 결과가 올라온 작업 id) — finished()
        self._res_lock = threading.Lock()
        # [업로드 초기화] 표시 파일 (out/tv/<tv>/reset-at). 이 시각 전에 시작한 보내기는 조각마다 확인해 그만둔다
        # — 자동 업로드 bat 처럼 따로 도는 프로그램이 큰 파일을 올리는 도중에 초기화해도, 끝난 뒤 우편함에 다시 생기지 않게
        from .config import ROOT, tv_dir
        self.reset_marker: Path | None = tv_dir(ROOT, cfg.tv) / "reset-at"

    def _check_reset(self, started: float) -> None:
        m = self.reset_marker
        try:
            if m is not None and m.stat().st_mtime >= started:
                raise Cancelled("업로드 초기화로 취소됨")
        except FileNotFoundError:
            pass

    def _branch(self, kind: str, id_: str = "") -> str:
        return "relay/%s/%s" % (self.tv, kind) + ("/" + id_ if id_ else "")

    # ── 보내기 ──
    def submit(self, job: Job, progress: Callable[[int, int], None] | None = None, lane: str = "job") -> str:
        """lane: "job" = 업로드·삭제 줄 (보낸 순서대로) · "get" = 받기 줄 (읽기만, TV 앱 1.11.4 부터 — 업로드 줄과 따로 처리)"""
        if lane not in LANES:
            raise ValueError("알 수 없는 줄: %s" % lane)
        id_ = new_id()
        started = time.time()
        blobs: dict[str, str] = {}
        total = len(job.chunks)
        for i, part in enumerate(job.chunks):
            self._check_reset(started)
            name = "d%d" % i
            blobs[name] = self.gh.create_blob(self.box.seal(part, aad(self.tv, "job", id_, name)))   # 조각마다 바로 올린다
            if progress:
                progress(i + 1, total)
        manifest = {"v": 1, "id": id_, "created": int(time.time() * 1000), "ops": job.ops}
        blobs["m"] = self.gh.create_blob(self.box.seal(json.dumps(manifest, ensure_ascii=False).encode("utf-8"), aad(self.tv, "job", id_, "m")))
        sha = self.gh.create_orphan_commit_of_blobs(blobs, "job")
        self._check_reset(started)
        self.gh.create_branch(self._branch(lane, id_), sha)
        return id_

    def cancel(self, id_: str) -> None:
        for lane in LANES:
            if lane == "job" or self.gh.ref_sha(self._branch(lane, id_)):
                try:
                    self.gh.delete_branch(self._branch(lane, id_))
                except Exception:
                    if lane == "job":
                        raise

    def pending(self, lanes: tuple[str, ...] = ("job",)) -> list[str]:
        out: list[str] = []
        for lane in lanes:
            out += [b.rsplit("/", 1)[-1] for b, _ in self.gh.matching(self._branch(lane) + "/")]
        return sorted(out)

    # ── 결과 ──
    def finished(self, max_age: float = 3.0) -> set[str]:
        """TV 가 결과를 올린 작업 id 들. 결과 브랜치 목록을 한 번에(바뀌지 않았으면 304 — 호출 한도에 안 셈) 보고
        max_age 초 안에 본 것은 다시 묻지 않는다. 작업마다 따로 묻던 것(결과가 없으면 404 — 한도에 셈)을 대신한다."""
        with self._res_lock:
            now = time.time()
            if self._res is None or now - self._res[0] > max_age:
                pre = self._branch("res") + "/"
                self._res = (now, {b[len(pre):] for b, _ in self.gh.matching(pre)})
            return self._res[1]

    def result(self, id_: str, keep: bool = False) -> dict[str, Any] | None:
        """결과가 아직 없으면 None. 있으면 풀어서 돌려주고(내려받기 파일은 'data' 에 bytes) res 브랜치를 지운다."""
        branch = self._branch("res", id_)
        sha = self.gh.ref_sha(branch)
        if not sha:
            return None
        files = self.gh.commit_files(sha)
        res = json.loads(self.box.open(self.gh.blob(files["m"]), aad(self.tv, "res", id_, "m")).decode("utf-8"))
        for r in res.get("results", []):
            if r.get("chunks") is not None:
                data = b"".join(self.box.open(self.gh.blob(files[n]), aad(self.tv, "res", id_, n)) for n in r["chunks"])
                if hashlib.sha256(data).hexdigest() != r.get("sha256"):
                    raise ValueError("내려받은 파일이 손상되었습니다: %s" % r.get("path"))
                r["data"] = data
        if not keep:
            self.gh.delete_branch(branch)
            with self._res_lock:
                if self._res is not None:
                    self._res[1].discard(id_)
        return res

    def wait(self, id_: str, timeout: float = 180, poll: float = 3, echo: Callable[[str], None] | None = None) -> dict[str, Any] | None:
        end = time.time() + timeout
        while time.time() < end:
            r = self.result(id_)
            if r is not None:
                return r
            time.sleep(poll)
        if echo:
            echo("시간 안에 TV 응답이 없습니다 — TV 가 켜져 있고 인터넷·원격 중계 설정이 되어 있는지 확인하세요. (작업은 TV 가 켜지면 처리됩니다)")
        return None

    def progress(self, max_age: float = 1.5) -> dict[str, tuple[int, int]]:
        """TV 가 결과를 올리는 중인 진행 (Firebase 만, 없으면 빈 dict)"""
        for st in _stores(self.gh):
            if isinstance(st, firebase.Fire):
                return st.progress(self.tv, max_age)
        return {}

    # ── TV 상태 ──
    def state(self, cache: Path | None = None) -> dict[str, Any] | None:
        """TV 상태. 상태 브랜치가 그대로면(ETag 304) 기억해 둔 내용/디스크 캐시(cache)를 써서 호출 1번으로 끝낸다."""
        sha = self.gh.ref_sha(self._branch("state"))
        if not sha:
            return None
        if self._state is None and cache is not None:
            try:
                c = json.loads(cache.read_text(encoding="utf-8"))
                if c.get("tv") == self.tv and c.get("sha") and isinstance(c.get("state"), dict):
                    self._state = (c["sha"], c["state"])
            except (OSError, ValueError):
                pass
        if self._state and self._state[0] == sha:
            st = dict(self._state[1])
        else:
            files = self.gh.commit_files(sha)
            st = json.loads(self.box.open(self.gh.blob(files["m"]), aad(self.tv, "state", "state", "m")).decode("utf-8"))
            self._state = (sha, dict(st))
            if cache is not None:
                try:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    tmp = cache.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"tv": self.tv, "sha": sha, "state": st}, ensure_ascii=False), encoding="utf-8")
                    os.replace(tmp, cache)
                except OSError:
                    pass
        return self._with_age(st)

    @staticmethod
    def _with_age(st: dict[str, Any]) -> dict[str, Any]:
        st["age_sec"] = max(0, int(time.time() - st.get("time", 0) / 1000))
        interval = int(st.get("interval", 10) or 10)
        # TV 는 바뀐 게 없으면 5분마다 한 번 상태를 다시 올린다 → 넉넉히 15분 동안 소식이 없을 때만 '꺼짐'
        # (6분으로 두면 TV 가 조금만 늦어도 켜짐/꺼짐이 깜박였다)
        st["online"] = st["age_sec"] < max(15 * 60, interval * 3)
        return st


# ── TV 무설정 연결 (연결 코드) — TV 앱 relay/Pairing.kt 와 짝 ──
PAIR_ITER = 200_000


def normalize_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def pair_secrets(code: str) -> tuple[str, bytes]:
    c = normalize_code(code)
    if len(c) != 8:
        raise ValueError("연결 코드는 TV 화면에 보이는 8글자(예: K7QM-4PXD)입니다")
    pid = hashlib.pbkdf2_hmac("sha256", c.encode(), b"tvpair-id", PAIR_ITER, 8).hex()
    key = hashlib.pbkdf2_hmac("sha256", c.encode(), b"tvpair-key", PAIR_ITER, 32)
    return pid, key


def pair(cfg: RelayConfig, code: str, gh: GitHub | None = None) -> str:
    """연결 정보(TV 이름·암호키·토큰)를 코드로 암호화해 올린다: Firebase(p/<id>, TV 1.12.0~)와 GitHub(relay/pair/<id>, 예전 TV) 둘 다.
    TV 가 어느 한쪽에서 가져가 지우면 연결된 것이다. 돌려주는 값: pair_done 에 넘길 이름"""
    import base64
    pid, key = pair_secrets(code)
    box = Box(base64.urlsafe_b64encode(key).decode().rstrip("="))
    info = dict(cfg.to_json(for_tv=True), fb=True)
    sealed = box.seal(json.dumps(info, ensure_ascii=False).encode("utf-8"), ("pair/%s/m" % pid).encode())
    branch = "relay/pair/" + pid
    sent = 0
    errors: list[str] = []
    if firebase.enabled():
        try:
            _fire(cfg.key).pair_put(pid, sealed)
            sent += 1
        except Exception as e:
            errors.append("Firebase: %s" % e)
    if gh is not None or (cfg.token.strip() and not cfg.bt_only):
        try:
            g = gh or _github(cfg)
            g.delete_branch(branch)
            g.create_branch(branch, g.create_orphan_commit({"m": sealed}, "pair"))
            sent += 1
        except Exception as e:
            errors.append("GitHub: %s" % e)
    if not sent:
        raise ValueError("연결 정보를 보내지 못했습니다 — " + " / ".join(errors))
    return branch


def pair_done(cfg: RelayConfig, branch: str, gh: GitHub | None = None) -> bool:
    """TV 가 가져갔는가 (Firebase 나 GitHub 어느 한쪽에서 지워졌으면). 가져갔으면 다른 쪽 것도 지운다"""
    pid = branch.rsplit("/", 1)[-1]
    on_fire = on_gh = None
    if firebase.enabled():
        try:
            on_fire = _fire(cfg.key).pair_exists(pid)
        except Exception:
            on_fire = None
    if gh is not None or (cfg.token.strip() and not cfg.bt_only):
        try:
            on_gh = (gh or _github(cfg)).ref_sha(branch) is not None
        except Exception:
            on_gh = None
    done = on_fire is False or on_gh is False
    if done:
        try:
            if on_fire:
                _fire(cfg.key).pair_delete(pid)
            if on_gh:
                (gh or _github(cfg)).delete_branch(branch)
        except Exception:
            pass
    return done


def read_local(path: str | Path) -> bytes:
    return Path(path).read_bytes()


SWEEP_MAX_AGE = 24 * 3600     # 하루 지난 브랜치는 지운다


def _stores(gh: Any) -> list[Any]:
    return [gh.primary, gh.secondary] if isinstance(gh, firebase.Dual) else [gh]


def sweep(gh: Any, max_age: float = SWEEP_MAX_AGE, now: float | None = None) -> list[str]:
    """중계 청소: 만든 지 하루(max_age)가 지난 작업·결과·받기·업로드·연결 코드를 TV 이름과 상관없이 모두 지운다
    (GitHub 레포와 Firebase 둘 다). TV 는 자기 이름 앞으로 온 것만 정리하므로, 안 쓰는 TV 이름(예전 이름 · 꺼진 그룹 TV)
    앞으로 간 작업은 영원히 남았다. TV 상태(relay/<tv>/state)는 지우지 않는다 — TV 가 꺼져 있을 때 마지막 파일 목록을 보여 준다.
    Firebase 에서는 보내다 끊겨 이름표 없이 남은 조각도 지운다. 돌려주는 값: 지운 브랜치 이름"""
    import calendar
    now = now or time.time()
    gone: list[str] = []
    for st in _stores(gh):
        try:
            refs = st.matching("relay")
        except Exception:
            continue
        for branch, sha in refs:
            parts = branch.split("/")
            if len(parts) < 3 or parts[0] != "relay" or parts[-1] == "state":
                continue
            t: float | None = None
            head = parts[-1].split("-")[0]
            if len(head) == 13 and head.isdigit():                      # 작업 id = <만든 시각 ms>-<임의>
                t = int(head) / 1000
            elif hasattr(st, "commit_time"):                            # Firebase: 묶음의 만든 시각
                try:
                    t = st.commit_time(sha)
                except Exception:
                    t = None
            else:                                                       # GitHub 연결 코드 등: 커밋 시각으로
                try:
                    d = st._json("GET", "git/commits/" + sha)
                    ds = ((d or {}).get("committer") or {}).get("date")
                    if ds:
                        t = calendar.timegm(time.strptime(ds, "%Y-%m-%dT%H:%M:%SZ"))
                except Exception:
                    t = None
            if t is not None and now - t > max_age:
                try:
                    st.delete_branch(branch)
                    gone.append(branch)
                except Exception:
                    pass
        if isinstance(st, firebase.Fire):
            try:
                st.sweep_orphans(max_age, now)
            except Exception:
                pass
    return gone

"""직원용 업로드 도구 (폴더 전용 HTML) — 관리자가 등록하고 HTML 을 '구워서' 나눠 준다.

  · 폴더마다 도구 1개: 도구 id(gid) + 그 폴더 전용 암호키. 관리자 키는 HTML 에 넣지 않는다.
  · 등록 = TV 로 {op:"grant"} 작업을 보낸다 → TV 가 그 키로 온 업로드를 그 폴더에만, png·js·json·html 만 받는다.
  · 새로 발급 = 옛 도구 폐기(revoke) + 새 키 → 옛 HTML 은 더 이상 동작하지 않는다.
  · 구운 HTML 은 브라우저만으로 동작 (Python 불필요). 한 번에 30MB 까지, 같은 이름은 덮어쓰기.
  · 업로드 비밀번호: 내려받을 때 정한 비밀번호로 폴더 열쇠·토큰을 잠가서(PBKDF2 → AES-256-GCM) 넣는다.
    HTML 파일만 가져가서는 아무것도 할 수 없고, 비밀번호가 맞아야 열쇠가 풀린다.
  · 공지사항 편집 도구(main 전용): 키 'main#공지' — main/공지.txt 하나만 읽기(get)·저장(put) 가능
  · 폴더 도구는 엑셀 붙여넣기용으로 그 폴더의 .json 을 읽을(get) 수 있다 (양식 확인 · 브라우저에 받아 둠)
보관: 이 폴더의 grants.json (키가 들어 있으므로 레포에 올리지 않는다). TV 마다 따로 — {"_v": 2, "tvs": {TV 이름: {폴더: 도구}}}
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

from .config import RelayConfig
from .crypto import Box, new_key
from .github import API

FILE_NAME = "grants.json"
TYPES = ["png", "js", "json", "html", "htm"]
MAX_UPLOAD = 30 * 1024 * 1024
NOTICE_KEY = "main#공지"                 # grants.json 의 키 (폴더 키와 겹치지 않게)
NOTICE_FILE = "공지.txt"
LOCK_ITER = 300_000
MIN_PASSWORD = 4
HERE = Path(__file__).resolve().parent


def _path(root: Path) -> Path:
    return root / FILE_NAME


def _read(root: Path) -> dict[str, Any]:
    try:
        d = json.loads(_path(root).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _current_tv(root: Path) -> str:
    from . import config
    try:
        cfg = config.load(root)
    except config.ConfigError:
        cfg = None
    return cfg.tv if cfg else config.DEFAULT_TV


def load(root: Path, tv: str | None = None) -> dict[str, dict[str, Any]]:
    """그 TV(기본: 지금 고른 TV)에 발급한 도구들 {폴더: 도구}"""
    d = _read(root)
    if d.get("_v") != 2:                        # 예전 형식(TV 한 대) — migrate 전이면 지금 TV 의 것으로 본다
        return d
    return dict((d.get("tvs") or {}).get(tv or _current_tv(root)) or {})


def save(root: Path, data: dict[str, dict[str, Any]], tv: str | None = None) -> None:
    d = _read(root)
    if d.get("_v") != 2:
        d = {"_v": 2, "tvs": {}}
    d.setdefault("tvs", {})[tv or _current_tv(root)] = data
    _path(root).write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def migrate(root: Path, first_tv: str) -> None:
    """예전 형식(TV 한 대) → 처음 TV 의 도구로"""
    d = _read(root)
    if not _path(root).is_file() or d.get("_v") == 2:
        return
    _path(root).write_text(json.dumps({"_v": 2, "tvs": {first_tv: d}}, ensure_ascii=False, indent=2), encoding="utf-8")


def is_notice(key: str) -> bool:
    return key == NOTICE_KEY


def new_grant(key: str) -> dict[str, Any]:
    g = {"gid": secrets.token_hex(8), "key": new_key(), "folder": key, "types": list(TYPES),
         "name": key.rsplit("/", 1)[-1], "created": int(time.time() * 1000), "status": "pending"}
    if is_notice(key):                      # 공지사항 편집 도구: main/공지.txt 만 읽고 쓴다
        g.update(folder=key.split("#", 1)[0], types=["txt"], files=[NOTICE_FILE], read=True, name="공지사항", kind="notice")
    return g


def grant_op(g: dict[str, Any]) -> dict[str, Any]:
    op = {"op": "grant", "gid": g["gid"], "key": g["key"], "folder": g["folder"], "types": g["types"],
          "name": g["name"], "maxBytes": 4 * 1024 * 1024 * 1024}
    if g.get("files"):
        op["files"] = g["files"]
    if g.get("read"):
        op["read"] = True
    return op


def file_name(g: dict[str, Any]) -> str:
    return "공지사항_편집.html" if g.get("kind") == "notice" else "%s_업로드.html" % g["name"]


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def lock_aad(gid: str) -> bytes:
    return ("tvtool/%s/lock" % gid).encode()


def lock(secret: dict[str, Any], password: str, gid: str, iterations: int = LOCK_ITER) -> dict[str, Any]:
    """비밀번호로 열쇠·토큰을 잠근다 (uploader.html 의 unlock 과 같은 방식)."""
    salt = os.urandom(16)
    k = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, 32)
    box = Box(base64.urlsafe_b64encode(k).decode().rstrip("="))
    sealed = box.seal(json.dumps(secret).encode(), lock_aad(gid))
    return {"salt": _b64(salt), "iter": iterations, "data": _b64(sealed)}


def unlock(lk: dict[str, Any], password: str, gid: str) -> dict[str, Any]:
    k = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(lk["salt"]), int(lk["iter"]), 32)
    box = Box(base64.urlsafe_b64encode(k).decode().rstrip("="))
    return json.loads(box.open(base64.b64decode(lk["data"]), lock_aad(gid)))


def bake(cfg: RelayConfig, g: dict[str, Any], password: str, tool_token: str = "", app: dict[str, Any] | None = None) -> str:
    """그 폴더 전용 업로드 HTML 한 파일을 만든다. 열쇠·토큰은 업로드 비밀번호로 잠가서 넣는다."""
    if len(password or "") < MIN_PASSWORD:
        raise ValueError("업로드 비밀번호는 %d자 이상으로 정하세요" % MIN_PASSWORD)
    bt_only = getattr(cfg, "bt_only", False)              # 블루투스 전용: GitHub 토큰·레포를 넣지 않는다 (블루투스로만 보냄)
    from . import firebase
    use_fb = not bt_only and firebase.enabled()
    if use_fb and cfg.token.strip():                      # TV 앱이 아직 1.11 이하이면(Firebase 를 안 봄) 예전처럼 GitHub 도구
        from .relay import _fire, tv_on_fire
        use_fb = tv_on_fire(_fire(cfg.key), cfg.tv)
    # 1.12.0~: 인터넷으로는 Firebase 로 보낸다 — GitHub 토큰을 도구에 넣지 않는다. 상자는 이 폴더 키에서 만든 것(관리자 상자와 다름)
    secret: dict[str, Any] = {"key": g["key"], "token": "" if (bt_only or use_fb) else (tool_token or cfg.token)}
    if use_fb:
        secret["box"] = firebase.box_of(g["key"])
    if app is not None and app.get("tsKey"):            # 직원 앱: Tailscale 인증 키 · TV 주소도 같은 비밀번호로 잠근다
        secret["ts"] = {"key": app["tsKey"], "addr": app.get("tsAddr") or ""}
    conf = {
        "v": 2, "repo": "" if bt_only else cfg.repo, "tv": cfg.tv, "gid": g["gid"], "lock": lock(secret, password, g["gid"]),
        "folder": g["folder"], "title": g["name"],
        "types": g["types"], "maxUpload": MAX_UPLOAD,
        "api": "" if bt_only else (os.environ.get("TVRELAY_GITHUB_API") or API),
        "bt": True,                              # 블루투스(TV 근처)로도 보낼 수 있음 — TV 앱 1.11.0 이상
        "app": app is not None,                  # 직원 앱(zip) 안의 화면 — 내장 Python 이 Tailscale → 블루투스로 전달 (TV 앱 1.11.2 이상)
    }
    if use_fb:                                   # Firebase 주소 (비밀 아님) — TV 앱 1.12.0 이상
        ep = firebase._endpoints()
        conf["fb"] = {k: ep[k] for k in ("auth", "token", "fs", "db", "ns", "project", "key")}
        conf["repo"], conf["api"] = "", ""
    if g.get("kind") == "notice":
        conf["file"] = NOTICE_FILE
    tpl = (HERE / ("notice.html" if g.get("kind") == "notice" else "uploader.html")).read_text(encoding="utf-8")
    js = json.dumps(conf, ensure_ascii=False).replace("</", "<\\/")
    if "/*__CONFIG__*/null" not in tpl:
        raise ValueError("uploader.html 템플릿이 올바르지 않습니다")
    if "/*__FBRELAY__*/" in tpl:            # Firebase 중계 (도구 공통)
        tpl = tpl.replace("/*__FBRELAY__*/", (HERE / "static" / "fbrelay.js").read_text(encoding="utf-8").replace("</", "<\\/"))
    if "/*__XLPASTE__*/" in tpl:            # 엑셀 붙여넣기 해석기 (관리자 화면과 같은 파일)
        xl = (HERE / "static" / "xlpaste.js").read_text(encoding="utf-8").replace("</", "<\\/")
        tpl = tpl.replace("/*__XLPASTE__*/", xl)
    return tpl.replace("/*__CONFIG__*/null", js)

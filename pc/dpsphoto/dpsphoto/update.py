"""token.txt 로 스스로 갱신하기 — dswcal·s4bridge 의 update.py 와 같은 방식, dpsphoto 것만.

폴더에 token.txt(GitHub 개인 액세스 토큰 한 줄)를 두면, 배포 브랜치의 pc/dpsphoto/dpsphoto/VERSION 을 확인해
새 버전이면 **dpsphoto/ 패키지와 dps_photos.bat 만** 통째로 내려받아 교체한다.
저장소 안에서 이 프로그램은 `pc/dpsphoto/` 폴더에 있으므로, 저장소 경로 `pc/dpsphoto/<x>` 가 PC 의 `<프로그램 폴더>/<x>` 다.

원칙 (s4bridge 와 같다)
  · 브랜치를 SHA 로 고정해 받는다 — 받는 도중 새 커밋이 올라와도 뒤섞이지 않는다.
  · 전부 받은 뒤에야 교체하고, 바꾸기 전에 backup/<시각>/ 로 백업한다.
  · 사용자 것(token.txt·account.json·settings.json·dps_photos.csv·out·venv·backup)은 절대 건드리지 않는다.
  · **지금 돌고 있는** .bat 은 덮어쓸 수 없으므로 <이름>_v<버전>.bat 로 떨어뜨린다. 그 파일을 실행하면
    첫머리의 self-heal 줄이 자기를 원본으로 되돌린다. 다른 .bat 은 그냥 덮어쓴다.
  · 받은 파일끼리 맞물리는지 자식 파이썬으로 한 번 임포트해 보고, 아니면 VERSION 을 안 올린다.
  · VERSION 은 맨 마지막에, 모든 파일이 맞을 때만 쓴다.
  · 버전이 같아도 배포와 내용이 다른 파일이 있으면(GitHub 트리의 blob SHA 와 로컬 파일의 SHA 비교) 다시 받는다 — 스스로 고친다.
  · 한 번에 하나만 갱신한다 (.update.lock).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

PKG_DIR = Path(__file__).resolve().parent          # <폴더>/dpsphoto
ROOT = PKG_DIR.parent
REPO = "seyoungjo1/tv-dashboard"
BRANCH = "claude/blissful-mayer-efdj4p"
API = "https://api.github.com"
PKG = "dpsphoto"
REPO_PREFIX = "pc/dpsphoto/"                            # 저장소 안에서 이 프로그램이 있는 폴더
VERSION_LOCAL = PKG + "/VERSION"                   # PC 기준 상대 경로
VERSION_PATH = REPO_PREFIX + VERSION_LOCAL         # 저장소 경로

INCLUDE_BAT = re.compile(r"^[A-Za-z0-9_\-]+\.bat$", re.I)
INCLUDE_TOP: tuple[str, ...] = ()
EXCLUDE_PREFIX = (PKG + "/__pycache__/",)
RUNNING_ENV = "DPSPHOTO_RUNNING_BAT"


class UpdateError(Exception):
    pass


def read_token(root: Path | None = None) -> str:
    p = (root or ROOT) / "token.txt"
    try:
        return p.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def local_version(root: Path | None = None) -> str:
    try:
        return ((root or ROOT) / VERSION_LOCAL).read_text(encoding="utf-8-sig").strip() or "0"
    except OSError:
        return "0"


def _get(path: str, token: str, raw: bool = False, timeout: float = 30) -> bytes:
    req = urllib.request.Request(
        API + path,
        headers={"Authorization": "Bearer " + token, "X-GitHub-Api-Version": "2022-11-28",
                 "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json",
                 "User-Agent": "dpsphoto-updater"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise UpdateError("토큰이 유효하지 않거나 권한이 없습니다 (HTTP %d). token.txt 를 확인하세요." % e.code) from None
        if e.code == 404:
            raise UpdateError("찾지 못했습니다 (HTTP 404): %s" % path) from None
        raise UpdateError("GitHub 오류 HTTP %d: %s" % (e.code, path)) from None


def branch_sha(token: str, branch: str = BRANCH) -> str:
    data = json.loads(_get("/repos/%s/branches/%s" % (REPO, quote(branch, safe="")), token))
    sha = (data.get("commit") or {}).get("sha")
    if not sha:
        raise UpdateError("브랜치 %s 의 커밋을 찾지 못했습니다" % branch)
    return sha


def remote_version(token: str, sha: str) -> str:
    return _get("/repos/%s/contents/%s?ref=%s" % (REPO, VERSION_PATH, sha), token, raw=True).decode("utf-8").strip()


def to_local(repo_path: str) -> str:
    """저장소 경로 → PC 상대 경로. 이 프로그램 것이 아니면 ''."""
    if not repo_path.startswith(REPO_PREFIX):
        return ""
    rel = repo_path[len(REPO_PREFIX):]
    if rel.startswith(EXCLUDE_PREFIX):
        return ""
    if rel.startswith(PKG + "/"):
        return rel
    if "/" not in rel and (INCLUDE_BAT.match(rel) or rel in INCLUDE_TOP):
        return rel
    return ""


def tree_entries(token: str, sha: str) -> dict[str, str]:
    """배포 커밋의 받는 파일(PC 상대 경로) → git blob SHA (GitHub 트리 API 한 번, 내려받기 없음)."""
    tree = json.loads(_get("/repos/%s/git/trees/%s?recursive=1" % (REPO, sha), token))
    if tree.get("truncated"):
        raise UpdateError("저장소가 너무 커서 파일 목록이 잘렸습니다(truncated)")
    out: dict[str, str] = {}
    for t in tree.get("tree", []):
        if t.get("type") != "blob" or not t.get("path"):
            continue
        rel = to_local(t["path"])
        if rel:
            out[rel] = str(t.get("sha") or "")
    if VERSION_LOCAL not in out:
        raise UpdateError("배포 브랜치에 %s 가 없습니다" % VERSION_PATH)
    return out


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def running_bat() -> str:
    """지금 돌고 있어서 덮어쓸 수 없는 배치 파일 이름. bat 이 DPSPHOTO_RUNNING_BAT 로 자기 경로를 넘긴다."""
    name = (os.environ.get(RUNNING_ENV) or "").strip().replace("\\", "/").rstrip("/")
    return (name.rsplit("/", 1)[-1] or "dps_photos.bat").lower()


def stale_paths(root: Path, entries: dict[str, str]) -> list[str]:
    """배포와 내용이 다른(또는 없는) 파일. 돌고 있는 .bat 은 옆 파일(_v)로 받은 것을 인정한다."""
    stale = []
    running = running_bat()
    for rel, sha in sorted(entries.items()):
        if rel == VERSION_LOCAL:
            continue
        dest = root / rel
        try:
            if dest.is_file() and git_blob_sha(dest.read_bytes()) == sha:
                continue
            if dest.name.lower() == running:
                alts = [a for a in root.glob(dest.stem + "_v*.bat") if git_blob_sha(a.read_bytes()) == sha]
                if alts:
                    continue
        except OSError:
            pass
        stale.append(rel)
    return stale


def download(token: str, sha: str, progress: Any = None, entries: dict[str, str] | None = None) -> dict[str, bytes]:
    paths = sorted(entries or tree_entries(token, sha))
    blobs: dict[str, bytes] = {}
    for i, p in enumerate(paths, 1):
        blobs[p] = _get("/repos/%s/contents/%s?ref=%s" % (REPO, quote(REPO_PREFIX + p), sha), token, raw=True)
        if progress:
            progress(i, len(paths), p)
    return blobs


IMPORT_PROBE = """\
import sys, importlib
sys.path.insert(0, sys.argv[1])
for m in sys.argv[2:]:
    try:
        importlib.import_module(m)
    except ModuleNotFoundError as e:
        if (getattr(e, "name", "") or "").split(".")[0] != "dpsphoto":
            continue
        sys.stderr.write("%s: %s\\n" % (m, e))
        raise SystemExit(1)
    except ImportError as e:
        sys.stderr.write("%s: %s\\n" % (m, e))
        raise SystemExit(1)
    except Exception:
        pass
"""


def import_check(blobs: dict[str, bytes], root: Path) -> list[str]:
    """받은 파일끼리 실제로 맞물리는지 자식 파이썬으로 한 번 임포트해 본다."""
    names = set(blobs)
    if PKG + "/__init__.py" not in names or not sys.executable:
        return []
    mods = [PKG]
    for rel in sorted(names):
        if not rel.startswith(PKG + "/") or not rel.endswith(".py"):
            continue
        stem = rel[len(PKG) + 1:-3]
        if "/" in stem or stem.startswith("__") or not stem.isidentifier():
            continue
        mods.append(PKG + "." + stem)
    try:
        done = subprocess.run([sys.executable, "-I", "-c", IMPORT_PROBE, str(root)] + mods,
                              cwd=str(root), capture_output=True, timeout=180)
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode == 0:
        return []
    tail = (done.stderr or b"").decode("utf-8", "replace").strip().splitlines()
    return ["새 파일끼리 맞물리지 않습니다: %s" % (tail[-1].strip() if tail else "임포트 실패")]


ALT_BAT = re.compile(r"^(.*)_v\d+\.bat$", re.I)


def sweep_alt_bats(root: Path, keep: set[str]) -> list[str]:
    """원본과 내용이 같아진 <이름>_v<버전>.bat 잔해를 지운다 (self-heal 이 끝난 것들)."""
    gone = []
    for alt in sorted(root.glob("*_v*.bat")):
        m = ALT_BAT.match(alt.name)
        if not m or alt.name in keep:
            continue
        orig = alt.with_name(m.group(1) + ".bat")
        try:
            if orig.is_file() and orig.read_bytes() == alt.read_bytes():
                alt.unlink()
                gone.append(alt.name)
        except OSError:
            pass
    return gone


def clear_pycache(root: Path) -> int:
    n = 0
    for d in (root / PKG).rglob("__pycache__"):
        try:
            shutil.rmtree(d)
            n += 1
        except OSError:
            pass
    return n


LOCK_NAME = ".update.lock"
LOCK_STALE_SEC = 15 * 60
LOCK_WAIT_SEC = 180


def acquire_lock(root: Path, wait: float = LOCK_WAIT_SEC, echo: Any = None, sleep: Any = time.sleep) -> bool:
    lock = root / LOCK_NAME
    waited = 0.0
    told = False
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            return True
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                continue
            if age > LOCK_STALE_SEC:
                try:
                    lock.unlink()
                except OSError:
                    pass
                continue
            if waited >= wait:
                return False
            if echo and not told:
                echo("다른 창이 업데이트하는 중입니다 — 끝날 때까지 기다립니다 (최대 %d초)…" % int(wait))
                told = True
            sleep(2)
            waited += 2
        except OSError:
            return True


def release_lock(root: Path) -> None:
    try:
        (root / LOCK_NAME).unlink()
    except OSError:
        pass


def apply(blobs: dict[str, bytes], version: str, root: Path | None = None) -> dict[str, list[str]]:
    """백업 후 교체. 실행 중인 .bat 은 새 이름으로 떨어뜨린다. 하나라도 어긋나면 VERSION 을 올리지 않는다."""
    root = root or ROOT
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = root / "backup" / stamp
    result: dict[str, list[str]] = {"changed": [], "same": [], "deferred": [], "failed": [], "backup": [str(backup)]}
    running = running_bat()
    put_off: set[str] = set()
    for rel, data in sorted(blobs.items()):
        if rel == VERSION_LOCAL:
            continue
        dest = root / rel
        try:
            old = dest.read_bytes() if dest.is_file() else None
            if old == data:
                result["same"].append(rel)
                continue
            if old is not None:
                b = backup / rel
                b.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(dest, b)
            if dest.name.lower() == running and old is not None:
                alt = dest.with_name("%s_v%s.bat" % (dest.stem, version.replace(".", "")))
                alt.write_bytes(data)
                result["deferred"].append(alt.name)
                put_off.add(rel)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            result["changed"].append(rel)
        except OSError as e:
            result["failed"].append("%s (%s)" % (rel, e))
    for rel, data in sorted(blobs.items()):
        if rel in put_off or rel == VERSION_LOCAL:
            continue
        try:
            if (root / rel).read_bytes() != data:
                result["failed"].append("%s (내용이 다릅니다)" % rel)
        except OSError as e:
            result["failed"].append("%s (%s)" % (rel, e))
    clear_pycache(root)
    result["swept"] = sweep_alt_bats(root, set(result["deferred"]))
    if not result["failed"]:
        result["failed"] += import_check(blobs, root)
    if result["failed"]:
        return result
    (root / VERSION_LOCAL).write_text(version, encoding="utf-8")
    return result


def run(check_only: bool = False, root: Path | None = None, echo: Any = print) -> int:
    root = root or ROOT
    token = read_token(root)
    if not token:
        echo("token.txt 가 없습니다. GitHub 토큰을 한 줄로 넣어 두면 자동 갱신이 켜집니다.")
        return 0
    here = local_version(root)
    try:
        sha = branch_sha(token)
        there = remote_version(token, sha)
    except UpdateError as e:
        echo("업데이트 확인 실패: %s" % e)
        return 0 if not check_only else 1
    except Exception as e:
        echo("업데이트 확인 실패 (%s) — 기존 파일로 진행합니다." % e.__class__.__name__)
        return 0
    if there == here:
        try:
            entries = tree_entries(token, sha)
            stale = stale_paths(root, entries)
        except Exception as e:
            echo("최신 버전입니다 (dpsphoto v%s). (파일 대조는 건너뜀: %s)" % (here, e.__class__.__name__))
            return 0
        if not stale:
            echo("최신 버전입니다 (dpsphoto v%s)." % here)
            return 0
        echo("버전은 v%s 인데 배포와 다른 파일이 %d개 있습니다 (지난 업데이트가 끝나지 않은 것) — 다시 받습니다: %s%s"
             % (here, len(stale), ", ".join(stale[:5]), " …" if len(stale) > 5 else ""))
    else:
        echo("업데이트: dpsphoto v%s → v%s" % (here, there))
        entries = None
    if check_only:
        return 1
    if not acquire_lock(root, echo=echo):
        echo("다른 창이 아직 업데이트 중입니다 — 이 창은 기존 파일로 진행합니다. 끝나면 이 창을 닫고 다시 실행하세요.")
        return 0
    try:
        if local_version(root) == there and not stale_paths(root, entries or tree_entries(token, sha)):
            echo("다른 창이 방금 업데이트를 끝냈습니다 (dpsphoto v%s)." % there)
            return 0
        blobs = download(token, sha, progress=lambda i, n, p: echo("  [%d/%d] %s" % (i, n, p)), entries=entries)
        res = apply(blobs, there, root)
    finally:
        release_lock(root)
    echo("바뀐 파일 %d개 · 그대로 %d개 · 백업 %s" % (len(res["changed"]), len(res["same"]), res["backup"][0]))
    for name in res["deferred"]:
        echo("  * 지금 돌고 있어 바꾸지 못한 %s 는 옆에 받아 두었습니다 — 그 파일을 한 번 실행하면 원본이 갱신됩니다." % name)
    if res.get("failed"):
        echo("")
        echo("바꾸지 못한 파일이 %d개 있습니다 — 버전은 v%s 그대로 둡니다. 다른 dpsphoto 창을 모두 닫고 다시 실행하면 이어서 받습니다."
             % (len(res["failed"]), local_version(root)))
        for line in res["failed"][:10]:
            echo("  · %s" % line)
        return 1
    echo("업데이트 완료 (dpsphoto v%s). 화면이 떠 있었다면 검은 창을 닫고 다시 실행하세요." % there)
    return 0

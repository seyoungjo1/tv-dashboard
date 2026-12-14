"""폴더 자동 업로드 .bat (관리자용).

관리자 화면에서 TV 폴더(예: 원가)를 고르고 [자동 업로드 .bat 받기] → `원가_자동업로드.bat`.
이 bat 을 PC 의 아무 폴더에나 옮겨 두고 실행하면 **bat 이 있는 폴더**의 파일(하위 폴더 포함)을 스캔해서
TV 의 그 폴더로 올린다. TV 와 버전이 같은 파일은 건너뛰고 바뀐 파일만 보낸다(versions.py).
작업 스케줄러에 걸 때는 인수 /q (끝나고 멈추지 않음).

bat 은 ASCII 만 (tvrun.bat 참고): 한글 TV 폴더 이름은 16진수로 넣고, 프로그램 위치는 짧은 경로(8.3)로 넣는다.
짧은 경로를 얻을 수 없으면(8.3 꺼짐) UTF-8 + chcp 65001 로 쓴다. bat 에는 키·토큰이 들어가지 않는다.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Callable

from . import backup, versions
from .relay import Cancelled, Job, Relay

# 한 번 실행에 보낼 수 있는 최대 크기 — 실수로 큰 파일(수백 MB)을 넣으면 TV 가 몇 시간 그것만 받느라 다른 업로드가 멈춘다.
# 넘으면 아무것도 보내지 않고 알린다 (큰 파일은 PC 프로그램 화면에서 직접 올린다)
RUN_MAX = 100 * 1024 * 1024

# 올리지 않는 파일
SKIP_EXT = {".bat", ".cmd", ".lnk", ".tmp", ".crdownload", ".part"}
SKIP_NAME = {"desktop.ini", "thumbs.db"}


def _short_path(p: Path) -> str:
    s = str(p)
    if os.name != "nt":
        return s
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(s, buf, 1024)   # type: ignore[attr-defined]
        return buf.value if 0 < n < 1024 else s
    except Exception:
        return s


def make(root: Path, folder: str, tv: str = "") -> tuple[str, bytes]:
    """tv: 올릴 TV 이름 — bat 에 넣어 두므로 화면에서 다른 TV 를 골라도 항상 이 TV 로 올라간다"""
    folder = folder.strip().strip("/")
    if not folder:
        raise ValueError("TV 폴더를 고르세요")
    if tv and not all(c.isascii() and (c.isalnum() or c in "-_.") for c in tv):
        raise ValueError("TV 이름이 올바르지 않습니다: %s" % tv)
    prog = _short_path(root.resolve())
    utf8 = not prog.isascii()
    lines = [
        "@echo off",
        *(["chcp 65001 >nul"] if utf8 else []),
        "REM ===========================================================",
        "REM  TV Dashboard - folder auto upload (made by tvrun.bat screen)",
        "REM  Put this file in ANY folder and run it: the files in the",
        "REM  folder where this .bat is (and its subfolders) are uploaded",
        "REM  to the TV folder below. Only changed files are sent.",
        "REM  Task Scheduler: add argument /q (no pause at the end).",
        "REM  Log: out\\sync.log in the program folder. Exit code 0 = done",
        *(["REM  TV: " + tv] if tv else []),
        "REM ===========================================================",
        "setlocal",
        'set "SRC=%~dp0."',
        'set "PROG=' + prog + '"',
        "set \"TVDIR=" + folder.encode("utf-8").hex() + "\"",
        'set "PYTHONUTF8=1"',
        'if not exist "%PROG%\\venv\\Scripts\\python.exe" goto NOPROG',
        'cd /d "%PROG%"',
        '"%PROG%\\venv\\Scripts\\python.exe" -m tvrelay sync "%SRC%" --to-hex %TVDIR% --wait 180' + (" --tv " + tv if tv else ""),
        'set "RC=%errorlevel%"',
        'if /i not "%~1"=="/q" pause',
        "exit /b %RC%",
        "",
        ":NOPROG",
        "echo [ERROR] TV relay program not found: %PROG%",
        "echo Run tvrun.bat once, then make this .bat again from the screen.",
        'if /i not "%~1"=="/q" pause',
        "exit /b 1",
        "",
    ]
    text = "\r\n".join(lines)
    name = "%s_자동업로드%s.bat" % (folder.rsplit("/", 1)[-1], "_" + tv if tv else "")
    return name, text.encode("utf-8" if utf8 else "ascii")


def scan(src: Path) -> list[tuple[str, Path]]:
    """올릴 파일 [(폴더 기준 상대 경로, 파일)] — 숨김·bat·임시 파일 제외"""
    out = []
    for f in sorted(src.rglob("*")):
        rel = f.relative_to(src)
        if any(part.startswith((".", "~$")) for part in rel.parts):
            continue
        if not f.is_file() or f.suffix.lower() in SKIP_EXT or f.name.lower() in SKIP_NAME:
            continue
        out.append((rel.as_posix(), f))
    return out


def run(root: Path, relay: Relay, src: Path, folder: str, wait: int = 180, force: bool = False,
        echo: Callable[[str], Any] = print) -> int:
    src = src.resolve()
    folder = folder.strip().strip("/")
    if not src.is_dir():
        echo("폴더가 없습니다: %s" % src)
        return 2
    files = scan(src)
    echo("[%s] %s → TV '%s' (파일 %d개 확인)" % (time.strftime("%Y-%m-%d %H:%M:%S"), src, folder, len(files)))
    from .config import tv_dir
    st = relay.state(tv_dir(root, relay.tv) / "state-cache.json") or {}
    tree = {e["p"]: e for e in st.get("tree") or []}
    if st and not st.get("online"):
        echo("  (TV 가 지금 오프라인입니다 — 켜지면 반영됩니다)")
    vers = versions.load(root, relay.tv)
    todo, same = [], 0
    from . import photo, video
    for rel, f in files:
        data = f.read_bytes()
        path = folder + "/" + rel
        if not force and versions.unchanged(tree, path, data, vers):
            same += 1
            continue
        if (video.is_main_path(path) and video.is_video(path)) or photo.is_photo(path):
            if photo.is_photo(path):
                data = photo.prepare(rel.rsplit("/", 1)[-1], data, echo)     # 사진은 1MB 이하로 (원본은 PC 에 그대로)
            else:
                data = video.prepare(rel.rsplit("/", 1)[-1], data, echo)     # 화면보호기 동영상은 TV 가 반드시 트는 규격으로
            if not force and versions.unchanged(tree, path, data, vers):
                same += 1
                continue
        todo.append((rel, path, data))
    if not todo:
        echo("바뀐 파일이 없습니다 (%d개 모두 TV 와 같음)" % same)
        return 0
    total = sum(len(d) for _, _, d in todo)
    if total > RUN_MAX:
        echo("보내지 않았습니다: 바뀐 파일이 %.0f MB 로 너무 큽니다 (한 번에 %d MB 까지)." % (total / 1048576, RUN_MAX // 1048576))
        for rel, _, d in sorted(todo, key=lambda x: -len(x[2]))[:5]:
            echo("  %s  %.1f MB" % (rel, len(d) / 1048576))
        echo("실수로 넣은 파일이면 이 폴더에서 빼 주세요. 정말 올릴 파일이면 PC 프로그램 화면에서 직접 올리세요.")
        return 4
    # 파일마다 따로 보낸다 — 큰 파일 하나가 끝날 때까지 작은 파일들이 기다리지 않게, 초기화하면 남은 것만 깔끔히 멈추게
    ids, sent = [], []
    for rel, path, data in todo:
        try:
            id_ = relay.submit(Job().put(path, data, True))
        except Cancelled:
            echo("업로드 초기화로 멈췄습니다 — 보낸 것 %d개, 남은 것 %d개는 보내지 않았습니다" % (len(sent), len(todo) - len(sent)))
            break
        versions.remember(vers, path, data)
        versions.save(root, vers, relay.tv)
        backup.record_put(root, relay.tv, path, data)      # 백업(tv-backup)에도 — 새 TV 연결 때 그대로 올림
        ids.append(id_)
        sent.append(rel)
        echo("  올림: %s (%.1f MB) — 작업 %s" % (rel, len(data) / 1048576, id_))
    echo("보냄: %d개 (%.1f MB), 그대로 %d개" % (len(sent), sum(len(d) for r, _, d in todo if r in sent) / 1048576, same))
    if wait <= 0 or not ids:
        return 0 if len(sent) == len(todo) else 5
    deadline = time.time() + wait
    ok = True
    for id_ in ids:
        res = relay.wait(id_, timeout=max(1, int(deadline - time.time())), echo=echo)
        if res is None:
            echo("TV 응답이 없습니다 — 남은 작업은 TV 가 켜지면 처리됩니다")
            return 3
        for x in [x for x in res.get("results", []) if not x.get("ok")]:
            echo("  실패: %s %s" % (x.get("path"), x.get("error", "")))
        ok = ok and bool(res.get("ok"))
    echo("완료: TV 에 반영했습니다" if ok else "일부 실패")
    return 0 if ok and len(sent) == len(todo) else 1


def main_sync(root: Path, relay: Relay, src: str, to: str, to_hex: str, wait: int, force: bool) -> int:
    folder = bytes.fromhex(to_hex).decode("utf-8") if to_hex else to
    log = root / "out" / "sync.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as fp:
        def echo(m: str) -> None:
            print(m, flush=True)
            fp.write(m + "\n")
            fp.flush()
        try:
            return run(root, relay, Path(src), folder, wait, force, echo)
        except Exception as e:
            echo("오류: %s: %s" % (e.__class__.__name__, e))
            return 1
        finally:
            fp.write("\n")


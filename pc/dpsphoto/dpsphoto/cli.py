"""명령줄 진입점 — python -m dpsphoto  (dps_photos.bat 이 부른다)

  (인수 없음)        화면 — 브라우저에 ui.html (127.0.0.1 로컬 서버): 계정 저장 · 저장 경로 · 지금 받기 · 받은 목록(사진) 보기
  fetch              글자 화면으로 받기: 계정이 없으면 묻고, SSO 로그인이 되면 Windows DPAPI 로 암호화해 저장한다
                     실패하면 진단(단계·주소·상태 코드·화면 요약)을 보여 주고 쿠키 / 브라우저 콘솔 명령으로 이어 간다
  /q                 묻지 않고 받기만 (작업 스케줄러용). 종료 코드 0 저장 · 1 로그인/받기 실패 · 2 저장된 계정 없음
  --out 경로          저장할 곳 — 폴더면 그 안에 dps_photos.csv, 파일 이름까지면 그 파일 (기본: 화면에서 정한 경로, 없으면 프로그램 폴더)
  account [clear]    회사 계정 다시 저장 / 지우기
  update [--check]   token.txt(GitHub 토큰 한 줄)로 최신 배포본 받기 — dps_photos.bat 이 시작할 때 먼저 부른다 (dswcal 과 같은 방식)
  <파일>             저장해 둔 DPS 응답이나 원가분석 product_images.json → <이름>_photos.csv (bat 에 끌어다 놓기)
  ※ 한 일을 out/dpsphoto.log 에 적는다 (단계·주소·상태 코드만 — 비밀번호·쿠키는 안 적는다)
"""
from __future__ import annotations

import getpass
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__

ROOT = Path(__file__).resolve().parent.parent
LOG_PATH = ROOT / "out" / "dpsphoto.log"
CSV_NAME = "dps_photos.csv"
log = logging.getLogger("dpsphoto")


def _console_utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass


def _setup_logging() -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, handlers=[logging.FileHandler(LOG_PATH, encoding="utf-8")],
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _ensure_deps(echo: Any = print) -> None:
    """requirements.txt 의 라이브러리가 없으면 지금 설치한다 (dswcal · s4bridge 와 같은 방식)."""
    import importlib

    req = Path(__file__).resolve().parent / "requirements.txt"
    for line in req.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        spec, _, cond = line.partition(";")
        parts = spec.split()
        if len(parts) < 2:
            continue
        pip_name, mod = parts[0], parts[1]
        if "win32" in cond and sys.platform != "win32":
            continue
        try:
            importlib.import_module(mod)
            continue
        except ImportError:
            pass
        echo("라이브러리 %s 가 없어 설치합니다…" % pip_name)
        try:
            done = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--only-binary=:all:", pip_name],
                                  capture_output=True, timeout=600)
            if done.returncode != 0:
                done = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", pip_name], capture_output=True, timeout=600)
            if done.returncode != 0:
                tail = (done.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-1:]
                echo("  설치 실패: %s" % (tail[0] if tail else "?"))
        except Exception as e:
            echo("  설치 실패: %s" % e)


def out_path(arg: str) -> Path:
    from . import settings

    return settings.output_path(ROOT, arg)


def ask_account() -> tuple[str, str]:
    uid = input("회사 SSO 아이디 (Enter = 건너뜀): ").strip()
    if not uid:
        return "", ""
    pw = getpass.getpass("비밀번호 (입력해도 화면에 안 보임): ")
    return uid, pw


def cmd_account(clear: bool) -> int:
    from . import account

    if clear:
        print("지웠습니다" if account.clear(ROOT) else "저장된 계정이 없습니다")
        return 0
    uid, pw = ask_account()
    if not uid or not pw:
        print("저장하지 않았습니다.")
        return 1
    if pw != getpass.getpass("비밀번호 다시: "):
        print("두 입력이 다릅니다. 저장하지 않았습니다.")
        return 1
    try:
        res = account.save(ROOT, uid, pw)
    except account.AccountError as e:
        print("저장하지 못했습니다: %s" % e)
        return 1
    log.info("account set user_id=%s", uid)
    print("저장했습니다 (%s). 이제 이 계정으로 로그인합니다." % res["path"])
    return 0


def save_last_response(body: bytes) -> Path | None:
    try:
        p = ROOT / "out" / "last_response.html"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)
        return p
    except OSError:
        return None


def print_trace(res: Any) -> None:
    if res is None or not res.trace.steps:
        return
    print("\n── 진단 (단계 · 방식 · 주소 · 상태 코드 — 비밀번호·쿠키 없음. 안 되면 이 부분을 보내 주세요) ──")
    for phase, method, url, status in res.trace.rows():
        print("  %-12s %-4s %s  %s" % (phase, method, url, status))
    for n in res.notes:
        print("  · %s" % n)
    for line in summary_lines(res):
        print(line)
    print("─" * 60)


def summary_lines(res: Any) -> list[str]:
    """DPS·포털 단계에서 받은 화면들의 요약 (값·비밀번호 없음) — 어디서 막혔는지 보려고."""
    from . import dps
    from .sso import safe_url_names

    out, seen = [], set()
    for phase, url, r in res.trace.pages:
        if not (phase.startswith("dps") or phase.startswith("portal")) or url in seen:
            continue
        seen.add(url)
        out.append("  [%s] %s  %s" % (phase, safe_url_names(url), getattr(r, "status_code", "")))
        out += ["      " + x for x in dps.page_summary(r)]
    return out


def to_clipboard(text: str) -> bool:
    if os.name != "nt":
        return False
    try:
        subprocess.run("clip", input=text.encode("ascii"), check=True, shell=True)
        return True
    except Exception:
        return False


def fallback(out: Path) -> int:
    """SSO 길이 안 될 때 — 브라우저 쿠키, 그다음 브라우저 콘솔 명령."""
    from . import dps
    from .sso import SsoError

    print()
    print("브라우저에서 DPS 에 이미 들어가 있다면 쿠키로도 됩니다.")
    print("  크롬 DPS 화면 → F12 → Network → 아무 요청 클릭 → Request Headers 의 \"Cookie:\" 값을 통째로 복사.")
    c = input("Cookie (Enter = 건너뜀): ").strip()
    if c:
        if c.lower().startswith("cookie:"):
            c = c[7:].strip()
        try:
            res = dps.run("", "", echo=lambda s: print("  " + s), cookie=c if "=" in c else "JSESSIONID=" + c)
            return finish(res, out)
        except SsoError as e:
            print("  실패: %s" % e)
    print()
    print("마지막 방법 — 브라우저에서 바로 받기:")
    snip = dps.console_snippet()
    if to_clipboard(snip):
        print("  콘솔 명령을 클립보드에 복사했습니다.")
    else:
        print("  아래 명령을 복사하세요:\n\n" + snip + "\n")
    print("  DPS 화면(로그인 상태) → F12 → Console → 붙여넣기 → Enter → 내려받기 폴더에 dps_photos.csv")
    print("  (콘솔이 붙여넣기를 막으면 \"allow pasting\" 을 한 번 입력한 뒤 다시 붙여넣기)")
    return 1


def finish(res: Any, out: Path) -> int:
    from . import dps

    from . import settings

    prefix = settings.sku_prefix(settings.load(ROOT))
    lst = dps.filter_listing(res.listing, prefix)
    print("거르기: %s (화면에서 바꿀 수 있습니다)" % dps.prefix_label(prefix))
    if not lst.rows:
        print("목록은 받았으나 사진 있는 SKU 가 0개입니다 (전체 %s개, %s)." % (lst.total, dps.prefix_label(prefix)))
        return 1
    p = dps.save_csv(lst.rows, out)
    dps.save_names(lst.rows, ROOT / "out" / "names.json")
    if lst.items:
        ap, n, c = dps.save_all_csv(lst.items, dps.all_path(out), lst.enc)
        print("전체 데이터도 저장했습니다: %s (%d줄 × %d칸)" % (ap, n, c))
    log.info("saved %s rows=%d total=%d keys=%s requests=%d", p, len(lst.rows), lst.total, ",".join(lst.keys), len(res.trace.steps))
    for n in res.notes:
        print("  · %s" % n)
    print()
    print("저장했습니다: %s" % p)
    print("  전체 %d개 중 사진 있는 SKU %d개 (열: %s)" % (lst.total, len(lst.rows), ", ".join(dps.CSV_HEADER)))
    if lst.keys:
        print("  DPS 목록의 칸 이름: %s" % ", ".join(lst.keys))
    if res.password_notice:
        log.warning("password notice: %s", res.password_notice)
        print("\n" + "!" * 60)
        print("  비밀번호 변경 안내창이 떴습니다: %s" % res.password_notice)
        print("  회사 비밀번호를 바꾼 뒤 'dps_photos.bat account' 로 저장된 비밀번호도 바꾸세요.")
        print("!" * 60)
    return 0


def cmd_fetch(quiet: bool, out: Path) -> int:
    from . import account, dps
    from .sso import SsoError

    acct = account.load(ROOT)
    for w in acct.warnings:
        print("주의: %s" % w)
    uid, pw, fresh = acct.user_id, acct.password, False
    if not acct.ready:
        if quiet:
            print("저장된 회사 계정이 없습니다 — dps_photos.bat 을 한 번 더블클릭해 아이디·비밀번호를 저장하세요.")
            return 2
        print("회사 SSO 계정으로 로그인합니다 (그룹웨어·dsin 과 같은 아이디·비밀번호).")
        uid, pw = ask_account()
        fresh = bool(uid and pw)
        if not fresh:
            return fallback(out)

    def remember() -> None:
        if not fresh:
            return
        try:
            account.save(ROOT, uid, pw)
            print("  (SSO 로그인 성공 — 계정을 이 PC 에 암호화해 저장했습니다. 다음부터는 묻지 않습니다)")
        except account.AccountError as e:
            print("  (계정은 저장하지 않았습니다: %s)" % e)

    print("dpsphoto %s — %s 계정으로 로그인해 DPS 사진 목록을 받습니다" % (__version__, uid))
    log.info("fetch start user_id=%s out=%s", uid, out)
    t0 = time.time()
    try:
        res = dps.run(uid, pw, echo=lambda s: print("  " + s), on_login=remember)
    except SsoError as e:
        res = getattr(e, "result", None)
        log.error("fetch failed: %s %s", e, json.dumps(res.trace.rows() if res else [], ensure_ascii=False))
        print("\n실패: %s" % e)
        if e.body:
            p = save_last_response(e.body)
            if p:
                print("  받은 응답 본문을 %s 에 남겼습니다." % p)
        print_trace(res)
        if res is not None and not res.login_ok and acct.ready:
            print("SSO 로그인이 안 됐습니다 — 비밀번호를 바꿨다면 'dps_photos.bat account' 로 다시 저장하세요.")
        return 1 if quiet else fallback(out)
    rc = finish(res, out)
    log.info("fetch done seconds=%.1f", time.time() - t0)
    return rc


def main(argv: list[str] | None = None) -> int:
    _console_utf8()
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-h", "--help", "/?"):
        print(__doc__)
        return 0
    files = [a for a in args if os.path.isfile(a)]
    if files:
        from . import dps

        for f in files:
            p, n = dps.convert_file(Path(f))
            print("[%s] %s" % (f, "사진 있는 SKU %d개 → %s" % (n, p) if n else "SKU·사진주소를 찾지 못했습니다"))
        return 0
    if args and args[0] == "update":
        from .update import run as update_run

        return update_run(check_only="--check" in args, root=ROOT)
    _setup_logging()
    _ensure_deps()
    if args and args[0] == "account":
        return cmd_account(clear=len(args) > 1 and args[1] == "clear")
    quiet = any(a.lower() in ("/q", "--quiet", "-q") for a in args)
    if not quiet and (not args or args[0] == "ui"):
        from .ui import serve

        return serve(ROOT, open_browser="--no-browser" not in args)
    from . import settings

    out = str(settings.load(ROOT).get("output_path") or "")
    if "--out" in args:
        i = args.index("--out")
        out = args[i + 1] if i + 1 < len(args) else ""
    print("DPS 제품 사진 주소 → CSV")
    print("=" * 50)
    return cmd_fetch(quiet, out_path(out))

"""화면 — 로컬 웹 서버(127.0.0.1) + ui.html. dps_photos.bat 을 더블클릭하면 뜬다. dswcal/ui.py 와 같은 방식.

  GET  /                    ui.html
  GET  /api/state           버전 · 계정 상태(비밀번호는 있는지만) · 저장 경로 · 마지막으로 만든 CSV
  POST /api/account         {user_id, password} 저장 — 아이디를 비우면 저장된 아이디 그대로 (비밀번호 변경)
  POST /api/account/clear   계정 지우기
  POST /api/setting         {output_path} → settings.json
  POST /api/fetch           {cookie?} → 지금 SSO 로그인해 DPS 사진 목록을 받아 CSV 저장 (긴 일 — 한 번에 하나만)
                            cookie 를 주면 로그인 없이 그 브라우저 쿠키로만 조회 (SSO 길이 안 될 때)
  GET  /api/rows?q=&limit=  만든 CSV 의 줄 (화면 표·사진 미리보기)
  GET  /api/snippet         브라우저 콘솔 명령 (마지막 수단)
  GET  /csv                 만든 CSV 내려받기
  GET  /csv/all             전체 데이터 CSV (DPS 목록의 모든 칸·모든 줄) 내려받기
  GET  /api/log             최근 진행 줄
비밀번호·쿠키는 응답에도 로그에도 넣지 않는다.
"""
from __future__ import annotations

import csv
import json
import logging
import threading
import traceback
import webbrowser
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from . import __version__

HERE = Path(__file__).resolve().parent
LOG_LINES: deque[str] = deque(maxlen=400)
LOCK = threading.Lock()
BUSY = [""]
log = logging.getLogger("dpsphoto.ui")


def echo(msg: str) -> None:
    LOG_LINES.append("%s %s" % (datetime.now().strftime("%H:%M:%S"), msg))
    print(msg, flush=True)


def read_csv(path: Path) -> list[list[str]]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    return rows[1:] if rows and rows[0][:1] == ["SKU"] else rows


class Api:
    def __init__(self, root: Path):
        self.root = root
        self.notice = ""

    def out(self) -> Path:
        from . import settings

        return settings.output_path(self.root, str(settings.load(self.root).get("output_path") or ""))

    # ── 상태 ──
    def state(self) -> dict[str, Any]:
        from . import account, settings

        cfg = settings.load(self.root)
        out = self.out()
        from .dps import all_path

        last: dict[str, Any] = {"path": str(out), "exists": out.is_file(), "all_exists": all_path(out).is_file()}
        if out.is_file():
            st = out.stat()
            last["saved_at"] = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
            try:
                last["rows"] = len(read_csv(out))
            except (OSError, ValueError, csv.Error):
                last["warning"] = "CSV 를 읽지 못했습니다"
        return {"ok": True, "version": __version__, "root": str(self.root), "account": account.load(self.root).describe(),
                "settings": {"output_path": str(cfg.get("output_path") or ""), "resolved_output": str(out),
                             "sku_prefix": settings.sku_prefix(cfg)},
                "last": last, "password_notice": self.notice, "busy": BUSY[0],
                "log_path": str(self.root / "out" / "dpsphoto.log")}

    # ── 회사 계정 ──
    def account_save(self, user_id: str, password: str) -> dict[str, Any]:
        from . import account

        try:
            cur = account.load(self.root)
            res = account.save(self.root, user_id or cur.user_id, password)
        except account.AccountError as e:
            return {"ok": False, "error": str(e)}
        self.notice = ""
        echo("회사 계정을 저장했습니다 (%s · %s)" % (res["user_id"], res["how"]))
        return {"ok": True, **res, "account": account.load(self.root).describe()}

    def account_clear(self) -> dict[str, Any]:
        from . import account

        removed = account.clear(self.root)
        echo("회사 계정을 지웠습니다" if removed else "저장된 계정이 없었습니다")
        return {"ok": True, "removed": removed, "account": account.load(self.root).describe()}

    # ── 설정 ──
    def setting(self, body: dict[str, Any]) -> dict[str, Any]:
        from . import settings

        if "sku_prefix" in body:
            try:
                v = settings.clean_prefix(str(body.get("sku_prefix") or ""))
            except ValueError as e:
                return {"ok": False, "error": str(e)}
            settings.save(self.root, sku_prefix=v)
            from .dps import prefix_label

            echo("거르기: %s" % prefix_label(v))
            return {"ok": True, "sku_prefix": v, "label": prefix_label(v)}
        if "output_path" not in body:
            return {"ok": False, "error": "바꿀 것이 없습니다"}
        v = str(body.get("output_path") or "").strip().strip('"')
        try:
            p = settings.output_path(self.root, v)
            p.parent.mkdir(parents=True, exist_ok=True)      # 지금 만들어 둬야 작업 스케줄러 실행이 실패하지 않는다
        except OSError as e:
            return {"ok": False, "error": "그 경로를 쓸 수 없습니다: %s" % e}
        settings.save(self.root, output_path=v)
        echo("저장 경로: %s" % p)
        return {"ok": True, "resolved_output": str(p)}

    # ── 지금 받기 ──
    def fetch(self, cookie: str = "") -> dict[str, Any]:
        from . import account, dps
        from .cli import save_last_response
        from .sso import SsoError

        cookie = cookie.strip()
        if cookie.lower().startswith("cookie:"):
            cookie = cookie[7:].strip()
        if cookie and "=" not in cookie:
            cookie = "JSESSIONID=" + cookie
        acct = account.load(self.root)
        if not cookie and not acct.ready:
            return {"ok": False, "error": "저장된 회사 계정이 없습니다 — 먼저 아이디·비밀번호를 저장하세요"}
        echo("받기 시작 (%s)" % ("브라우저 쿠키로" if cookie else "%s 계정으로 SSO 로그인" % acct.user_id))
        try:
            res = dps.run(acct.user_id, acct.password, echo=echo, cookie=cookie)
        except SsoError as e:
            from .cli import summary_lines

            r = getattr(e, "result", None)
            if e.body:
                save_last_response(e.body)
            echo("실패: %s" % e)
            log.error("ui fetch failed: %s %s", e, json.dumps(r.trace.rows() if r else [], ensure_ascii=False))
            return {"ok": False, "error": str(e), "login_ok": bool(r and r.login_ok), "cookie": bool(cookie),
                    "trace": r.trace.rows() if r else [], "notes": r.notes if r else [],
                    "summary": [x.strip() for x in summary_lines(r)] if r else []}
        from . import settings

        prefix = settings.sku_prefix(settings.load(self.root))
        lst = dps.filter_listing(res.listing, prefix)
        for n in res.notes:
            echo("· " + n)
        echo("거르기: %s" % dps.prefix_label(prefix))
        if not lst.rows:
            echo("목록은 받았으나 사진 있는 SKU 가 0개입니다 (전체 %s개, %s)" % (lst.total, dps.prefix_label(prefix)))
            return {"ok": False, "error": "목록은 받았으나 사진 있는 SKU 가 0개입니다 (전체 %s개, %s)" % (lst.total, dps.prefix_label(prefix)),
                    "keys": lst.keys, "trace": res.trace.rows(), "notes": res.notes}
        out = self.out()
        try:
            p = dps.save_csv(lst.rows, out)
            dps.save_names(lst.rows, self.root / "out" / "names.json")
            all_info = dps.save_all_csv(lst.items, dps.all_path(out), lst.enc) if lst.items else None
        except OSError as e:
            echo("저장 실패: %s" % e)
            return {"ok": False, "error": "받기는 됐으나 %s 에 저장하지 못했습니다: %s" % (out, e)}
        named = sum(1 for r in lst.rows.values() if r[2])
        echo("저장했습니다: %s (전체 %d개 중 사진 있는 SKU %d개)" % (p, lst.total, len(lst.rows)))
        if all_info:
            echo("전체 데이터도 저장했습니다: %s (%d줄 × %d칸)" % all_info)
        log.info("ui saved %s rows=%d total=%d keys=%s", p, len(lst.rows), lst.total, ",".join(lst.keys))
        if res.password_notice:
            self.notice = res.password_notice
            echo("!! 비밀번호 변경 안내창이 떴습니다: %s — 회사 비밀번호를 바꾼 뒤 위의 [비밀번호 변경] 으로 저장된 것도 바꾸세요" % res.password_notice)
        return {"ok": True, "path": str(p), "rows": len(lst.rows), "total": lst.total, "named": named, "keys": lst.keys,
                "requests": len(res.trace.steps), "notes": res.notes, "password_notice": res.password_notice,
                "all_path": str(all_info[0]) if all_info else "", "all_rows": all_info[1] if all_info else 0,
                "all_cols": all_info[2] if all_info else 0, "filter": dps.prefix_label(prefix)}

    def rows(self, q: str, limit: int) -> dict[str, Any]:
        out = self.out()
        if not out.is_file():
            return {"ok": True, "rows": [], "total": 0, "matched": 0}
        try:
            rows = read_csv(out)
        except (OSError, ValueError, csv.Error) as e:
            return {"ok": False, "error": "CSV 를 읽지 못했습니다: %s" % e}
        from .dps import load_names

        names = load_names(self.root / "out" / "names.json")
        rows = [r[:2] + [names.get(r[0], "") if len(r) < 3 else r[2]] for r in rows if len(r) >= 2]
        q = q.strip().lower()
        hit = [r for r in rows if not q or any(q in c.lower() for c in r)]
        return {"ok": True, "rows": hit[:limit], "total": len(rows), "matched": len(hit)}

    # ── 라우팅 ──
    def dispatch(self, method: str, path: str, q: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, Any]:
        if method == "GET" and path == "/api/state":
            return 200, self.state()
        if method == "GET" and path == "/api/log":
            return 200, {"ok": True, "lines": list(LOG_LINES), "busy": BUSY[0]}
        if method == "GET" and path == "/api/rows":
            try:
                limit = max(1, min(2000, int((q.get("limit") or ["300"])[0])))
            except ValueError:
                limit = 300
            return 200, self.rows((q.get("q") or [""])[0], limit)
        if method == "GET" and path == "/api/snippet":
            from .dps import console_snippet

            return 200, {"ok": True, "snippet": console_snippet()}
        if method == "POST" and path == "/api/account":
            return 200, self.account_save(str(body.get("user_id", "")), str(body.get("password", "")))
        if method == "POST" and path == "/api/account/clear":
            return 200, self.account_clear()
        if method == "POST" and path == "/api/setting":
            return 200, self.setting(body)
        if method == "POST" and path == "/api/fetch":
            if not LOCK.acquire(blocking=False):
                return 409, {"ok": False, "busy": True, "error": "앞 작업(%s)이 아직 돌고 있습니다" % BUSY[0]}
            BUSY[0] = "fetch"
            try:
                return 200, self.fetch(str(body.get("cookie") or ""))
            finally:
                BUSY[0] = ""
                LOCK.release()
        return 404, {"ok": False, "error": "not found: %s %s" % (method, path)}


def make_handler(api: Api):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def _send(self, code: int, body: Any, ctype: str = "application/json; charset=utf-8", extra: dict | None = None) -> None:
            data = body if isinstance(body, bytes) else str(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            try:
                self.wfile.write(data)
            except Exception:
                pass

        def _body(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or 0)
            try:
                d = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
                return d if isinstance(d, dict) else {}
            except Exception:
                return {}

        def _handle(self, method: str) -> None:
            u = urlsplit(self.path)
            if method == "GET" and u.path in ("/", "/index.html", "/ui.html"):
                f = HERE / "ui.html"
                if not f.exists():
                    return self._send(500, "ui.html 이 없습니다.", "text/plain; charset=utf-8")
                return self._send(200, f.read_bytes(), "text/html; charset=utf-8")
            if method == "GET" and u.path in ("/csv", "/csv/all"):
                from .dps import all_path

                out = api.out() if u.path == "/csv" else all_path(api.out())
                if not out.is_file():
                    return self._send(404, "아직 만든 CSV 가 없습니다.", "text/plain; charset=utf-8")
                return self._send(200, out.read_bytes(), "text/csv; charset=utf-8",
                                  {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(out.name)})
            # 다른 사이트의 페이지가 로컬 서버를 부르지 못하게 — 같은 출처(127.0.0.1)에서 온 요청만
            origin = self.headers.get("Origin") or ""
            if method == "POST" and origin and urlsplit(origin).hostname not in ("127.0.0.1", "localhost"):
                return self._send(403, json.dumps({"ok": False, "error": "forbidden origin"}))
            try:
                code, obj = api.dispatch(method, u.path, parse_qs(u.query), self._body() if method == "POST" else {})
            except Exception as e:
                code, obj = 500, {"ok": False, "error": "%s: %s" % (e.__class__.__name__, e), "trace": traceback.format_exc()[-1500:]}
            self._send(code, json.dumps(obj, ensure_ascii=False, default=str))

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    return H


def serve(root: Path, port: int = 8768, open_browser: bool = True) -> int:
    api = Api(root)
    srv = None
    for p in range(port, port + 20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), make_handler(api))
            port = p
            break
        except OSError:
            continue
    if srv is None:
        print("화면을 띄울 포트를 찾지 못했습니다 (%d~%d)" % (port, port + 19))
        return 1
    url = "http://127.0.0.1:%d/" % port
    print("\n" + "=" * 60)
    print("  dpsphoto %s — DPS 사진 주소 받기 화면을 브라우저에 엽니다:  %s" % (__version__, url))
    print("  브라우저가 저절로 안 뜨면 위 주소를 주소창에 넣으세요.")
    print("  이 검은 창은 화면의 엔진입니다 — 닫으면 화면이 꺼집니다. (끝낼 때 Ctrl+C)")
    print("=" * 60)
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0

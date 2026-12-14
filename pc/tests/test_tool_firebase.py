"""직원 업로드 도구 · 공지 도구 (구운 HTML) 의 Firebase 보내기 — 실제 크로미움 + 가짜 Firebase + 가짜 TV(아래 FakeFireTv).
도구에는 GitHub 토큰이 들어가지 않고, 도구 전용 상자(폴더 키에서 만든 것)만 쓴다."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.fake_firebase import FakeFirebase
from tests.test_uploader_bt import HERE, _env
from tvrelay import config, firebase, grants, relay
from tvrelay.crypto import Box, aad


def _browser_ok() -> bool:
    import shutil
    if not shutil.which("node"):
        return False
    r = subprocess.run(["node", "-e", "try{require('playwright-core')}catch(e){require('playwright')}"], capture_output=True, env=_env())
    return r.returncode == 0


class FakeFireTv:
    """TV 흉내: 도구마다 그 도구 상자의 up 줄을 보고, 규칙(폴더 안)만 지켜 반영하고, 결과를 도구 키로 암호화해 돌려준다."""

    def __init__(self, tv: str, tools: dict[str, dict]):
        self.tv, self.tools = tv, tools
        self.files: dict[str, bytes] = {}
        self.stop = False
        self.errors: list[str] = []
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        stores = {gid: firebase.Fire(t["key"]) for gid, t in self.tools.items()}
        while not self.stop:
            for gid, st in stores.items():
                try:
                    self._once(gid, st)
                except Exception as e:                    # pragma: no cover
                    self.errors.append(repr(e))
            time.sleep(0.3)

    def _once(self, gid: str, st) -> None:
        t, box = self.tools[gid], Box(self.tools[gid]["key"])
        for branch, cid in st.matching("relay/%s/up/" % self.tv):
            id_ = branch.rsplit("/", 1)[-1]
            kind = "up/" + gid
            files = st.commit_files(cid)
            man = json.loads(box.open(st.blob(files["m"]), aad(self.tv, kind, id_, "m")))
            results = []
            for op in man["ops"]:
                path = op["path"]
                if not path.startswith(t["folder"] + "/"):
                    results.append({"op": op["op"], "path": path, "ok": False, "error": "폴더 밖"}); continue
                if op["op"] == "put":
                    self.files[path] = b"".join(box.open(st.blob(files[n]), aad(self.tv, kind, id_, n)) for n in op["chunks"])
                    results.append({"op": "put", "path": path, "ok": True})
                elif op["op"] == "get":
                    f = self.files.get(path)
                    results.append({"op": "get", "path": path, "ok": True, "exists": f is not None, "text": (f or b"").decode()})
            listing = [{"p": p, "s": len(d)} for p, d in self.files.items() if p.startswith(t["folder"] + "/")]
            res = {"v": 1, "id": id_, "ok": all(r["ok"] for r in results), "results": results, "folder": t["folder"],
                   "maxBytes": 10 ** 9, "used": sum(x["s"] for x in listing), "files": listing, "time": int(time.time() * 1000)}
            m = st.create_blob(box.seal(json.dumps(res, ensure_ascii=False).encode(), aad(self.tv, "res", id_, "m")))
            st.create_branch("relay/%s/res/%s" % (self.tv, id_), st.create_orphan_commit_of_blobs({"m": m}, "res"))
            st.delete_branch(branch)


class RealEmulator:
    """FIREBASE_EMU=1: 가짜 대신 진짜 Firebase 에뮬레이터(127.0.0.1:9099/8080/9000, 규칙 firebase/ 적용)에 붙인다 — CI"""
    H = "http://127.0.0.1"

    def env(self) -> dict[str, str]:
        return {"TVRELAY_FIREBASE": "1", "TVRELAY_FB_AUTH": self.H + ":9099/identitytoolkit.googleapis.com",
                "TVRELAY_FB_TOKEN": self.H + ":9099/securetoken.googleapis.com", "TVRELAY_FB_FS": self.H + ":8080",
                "TVRELAY_FB_DB": self.H + ":9000", "TVRELAY_FB_NS": "demo-tvrelay-default-rtdb",
                "TVRELAY_FB_PROJECT": "demo-tvrelay", "TVRELAY_FB_KEY": "fake-api-key"}

    def box_docs(self, box: str) -> list[str]:
        import urllib.request
        out = []
        for coll in ("r", "c", "o"):
            req = urllib.request.Request("%s:8080/v1/projects/demo-tvrelay/databases/(default)/documents/b/%s/%s" % (self.H, box, coll),
                                         headers={"Authorization": "Bearer owner"})          # 에뮬레이터 관리자 (규칙 무시)
            with urllib.request.urlopen(req, timeout=30) as r:
                out += [coll + "/" + d["name"].rsplit("/", 1)[-1] for d in json.loads(r.read() or b"{}").get("documents", [])]
        return out

    def close(self) -> None:
        pass


class ToolFirebaseTest(unittest.TestCase):
    def test_baked_tools_upload_through_firebase_without_github_token(self) -> None:
        if not _browser_ok():
            self.skipTest("node/playwright 없음")
        fake = RealEmulator() if os.environ.get("FIREBASE_EMU") == "1" else FakeFirebase()
        env = mock.patch.dict(os.environ, fake.env())
        env.start()
        firebase._SHARED.clear()
        relay._ON_FIRE.clear()
        try:
            root = Path(tempfile.mkdtemp())
            cfg = config.setup("", "o/relay", "osan1", root)          # GitHub 토큰 없이
            g = grants.new_grant("원가"); g["status"] = "active"
            n = grants.new_grant(grants.NOTICE_KEY); n["status"] = "active"
            tv = FakeFireTv("osan1", {g["gid"]: {"key": g["key"], "folder": "원가"}, n["gid"]: {"key": n["key"], "folder": "main"}})
            tv.files["main/공지.txt"] = "첫 공지\n둘째 공지\n".encode()
            up = root / "원가_업로드.html"; up.write_text(grants.bake(cfg, g, "pw1234"), encoding="utf-8")
            no = root / "공지.html"; no.write_text(grants.bake(cfg, n, "pw1234"), encoding="utf-8")
            text = up.read_text(encoding="utf-8")
            self.assertNotIn("github_pat", text)
            self.assertIn('"fb"', text)
            data = root / "sd.json"
            data.write_bytes(json.dumps({"rows": [1, 2, 3]}).encode())
            r = subprocess.run(["node", str(HERE / "browser_fb.cjs"), str(up), str(no), "pw1234", str(data)],
                               capture_output=True, text=True, timeout=300, env=_env())
            out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {"error": r.stderr}
            tv.stop = True
            self.assertNotIn("error", out, out)
            self.assertIn("완료!", out["msg"], out)
            self.assertEqual(json.loads(tv.files["원가/sd.json"]), {"rows": [1, 2, 3]})
            self.assertIn("불러왔습니다 (2개)", out["loaded"], out)
            self.assertIn("저장했습니다", out["nmsg"], out)
            self.assertEqual(tv.files["main/공지.txt"].decode().splitlines()[0], "Firebase 공지 시험")
            self.assertFalse([l for l in out["logs"] if l.startswith("pageerror")], out["logs"])
            self.assertEqual(tv.errors, [])
            # 다 끝나면 도구 상자에 아무것도 남지 않는다 (결과도 도구가 읽고 지움)
            time.sleep(1)
            for t in (g, n):
                self.assertEqual(fake.box_docs(firebase.box_of(t["key"])), [])
        finally:
            env.stop()
            fake.close()


if __name__ == "__main__":
    unittest.main()

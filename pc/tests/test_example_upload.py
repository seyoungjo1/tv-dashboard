"""docs/examples/upload_json.py (다른 프로그램용 예제)를 그대로 실행 — 가짜 Firebase(또는 FIREBASE_EMU=1 이면 진짜 에뮬레이터) + 가짜 TV.
문서대로 하면 정말 올라가고, 결과를 읽고, 다 지워지는지."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.fake_firebase import FakeFirebase
from tests.test_tool_firebase import FakeFireTv, RealEmulator
from tvrelay import firebase, grants

EXAMPLE = Path(__file__).resolve().parents[2] / "docs" / "examples" / "upload_json.py"


class ExampleUploadTest(unittest.TestCase):
    def test_example_uploads_json_with_grant_key_and_leaves_nothing(self) -> None:
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.skipTest("cryptography 없음")
        fake = RealEmulator() if os.environ.get("FIREBASE_EMU") == "1" else FakeFirebase()
        env = dict(os.environ, **fake.env())
        firebase._SHARED.clear()
        try:
            root = Path(tempfile.mkdtemp())
            g = grants.new_grant("원가"); g["status"] = "active"
            (root / "grants.json").write_text(json.dumps({"_v": 2, "tvs": {"osan1": {"원가": g}}}, ensure_ascii=False), encoding="utf-8")
            with mock.patch.dict(os.environ, fake.env()):
                tv = FakeFireTv("osan1", {g["gid"]: {"key": g["key"], "folder": "원가"}})
            data = {"rows": [{"품목": "당류", "값": i} for i in range(60000)]}          # 약 2MB → 조각 여러 개
            src = root / "sd.json"
            src.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            r = subprocess.run([sys.executable, str(EXAMPLE), "--grants", str(root / "grants.json"), "--tv", "osan1",
                                "--folder", "원가", str(src), "원가/sd.json"], capture_output=True, text=True, timeout=240, env=env)
            tv.stop = True
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("성공 원가/sd.json", r.stdout)
            self.assertEqual(json.loads(tv.files["원가/sd.json"]), data)
            self.assertEqual(tv.errors, [])
            time.sleep(1)
            self.assertEqual(fake.box_docs(firebase.box_of(g["key"])), [])
        finally:
            fake.close()


if __name__ == "__main__":
    unittest.main()

"""PC 화면(ui.html)을 실제 크로미움으로 — 미리보기 메뉴를 누르면 그 폴더 화면으로 바뀌는지 · 여러 파일 골라 한 번에 삭제."""
from __future__ import annotations

import json
import subprocess
import unittest

from tests.test_tool_firebase import _browser_ok
from tests.test_uploader_bt import HERE, _env


class UiBrowserTest(unittest.TestCase):
    def test_menu_switches_preview_and_multi_delete(self) -> None:
        if not _browser_ok():
            self.skipTest("node/playwright 없음")
        r = subprocess.run(["node", str(HERE / "browser_ui.cjs"), str(HERE.parent / "tvrelay" / "ui.html")],
                           capture_output=True, text=True, timeout=120, env=_env())
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {"error": r.stderr}
        self.assertNotIn("error", out, out)
        self.assertIn("/preview/SHE팀/index.html", out["before"])
        self.assertIn("/preview/생산팀/index.html", out["after"], "미리보기 메뉴를 눌러도 화면이 바뀌지 않음")
        self.assertEqual(out["picked"], ["SHE팀/index.html", "SHE팀/a.png", "SHE팀/b.png", "SHE팀/c.json"])
        self.assertEqual(len(out["sent"]), 1, "여러 개 삭제는 작업 하나로")
        self.assertEqual([o["path"] for o in out["sent"][0]["ops"]], out["picked"])
        self.assertTrue(all(o["op"] == "delete" for o in out["sent"][0]["ops"]))
        self.assertEqual([l for l in out["logs"] if l.startswith("dialog")], ["dialog 4개를 TV 에서 삭제할까요?"])
        self.assertFalse([l for l in out["logs"] if l.startswith("pageerror")], out["logs"])


if __name__ == "__main__":
    unittest.main()

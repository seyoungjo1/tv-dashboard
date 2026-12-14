"""미리보기(GitHub): 큰 파일은 받지 않고, 작업 하나는 작게 — 한 작업이 TV 에서 막혀 뒤 작업(삭제 등)이 멈추지 않게"""
import os
import tempfile
import unittest
from pathlib import Path

from tvrelay import config, ui
from tvrelay.crypto import Box
from tvrelay.github import GitHub

from .fake_github import FakeGitHub
from .test_groups_flow import publish_state


class PreviewSplitTest(unittest.TestCase):
    def test_split_and_skip_big(self):
        fake = FakeGitHub()
        old = os.environ.get("TVRELAY_GITHUB_API")
        os.environ["TVRELAY_GITHUB_API"] = fake.base
        try:
            root = Path(tempfile.mkdtemp())
            cfg = config.setup("tok", "o/relay", "tv1", root)
            gh = GitHub(cfg.repo, cfg.token, base=fake.base)
            store = {"a/icon.png": b"i" * 1000, "a/index.html": b"h" * 2000,
                     "a/big.json": b"x" * (6 * 1024 * 1024), "a/big2.json": b"y" * (6 * 1024 * 1024),
                     "a/huge.mp4": b"v" * (ui.Api.PREVIEW_FILE_MAX + 1)}
            store.update({"m%d/icon.png" % i: b"p" for i in range(30)})
            publish_state(gh, Box(cfg.key), "tv1", store)
            api = ui.Api(root)
            api.state()
            r = api.request_preview({"paths": list(store)})
            jobs = gh.matching("relay/tv1/job/")
            self.assertEqual(len(jobs), len(r["ids"]))
            sizes = {}
            for id_ in r["ids"]:
                paths = api.preview_jobs[id_]
                self.assertLessEqual(len(paths), 20)
                self.assertLessEqual(sum(len(store[p]) for p in paths), ui.Api.PREVIEW_JOB_MAX)
                for p in paths:
                    sizes[p] = id_
            self.assertNotIn("a/huge.mp4", sizes)                       # 큰 파일은 미리보기로 받지 않음
            self.assertEqual(set(sizes), set(store) - {"a/huge.mp4"})
            self.assertNotEqual(sizes["a/big.json"], sizes["a/big2.json"])  # 6MB + 6MB 는 한 작업에 넣지 않음
            # 다시 요청해도 이미 받는 중인 것은 또 보내지 않는다
            r2 = api.request_preview({"paths": list(store)})
            self.assertEqual(sorted(r2["ids"]), sorted(r["ids"]))
            self.assertEqual(len(gh.matching("relay/tv1/job/")), len(jobs))
        finally:
            if old is None:
                os.environ.pop("TVRELAY_GITHUB_API", None)
            else:
                os.environ["TVRELAY_GITHUB_API"] = old
            fake.close()


if __name__ == "__main__":
    unittest.main()

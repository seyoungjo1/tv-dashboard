"""미리보기(GitHub): 큰 파일은 받지 않고, 작업 하나는 작게 — 한 작업이 TV 에서 막혀 뒤 작업(삭제 등)이 멈추지 않게"""
import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from tvrelay import backup, config, ui
from tvrelay.crypto import Box, aad
from tvrelay.github import GitHub

from .fake_github import FakeGitHub
from .test_groups_flow import publish_state


def publish_state_h(gh, box, tv, store, t=1000):
    """TV 처럼 파일마다 버전(h = SHA-256)·수정 시각(t)을 실어 상태를 올린다"""
    tree = [{"p": p, "s": len(b), "t": t, "h": hashlib.sha256(b).hexdigest()} for p, b in store.items()]
    m = box.seal(json.dumps({"v": 1, "time": int(time.time() * 1000), "tree": tree}).encode(), aad(tv, "state", "state", "m"))
    if gh.ref_sha("relay/%s/state" % tv):
        gh.delete_branch("relay/%s/state" % tv)
    gh.create_branch("relay/%s/state" % tv, gh.create_orphan_commit({"m": m}, "state"))


class PreviewSplitTest(unittest.TestCase):
    def test_only_changed_files_are_requested(self):
        fake = FakeGitHub()
        old = os.environ.get("TVRELAY_GITHUB_API")
        os.environ["TVRELAY_GITHUB_API"] = fake.base
        try:
            root = Path(tempfile.mkdtemp())
            cfg = config.setup("tok", "o/relay", "tv1", root)
            gh = GitHub(cfg.repo, cfg.token, base=fake.base)
            box = Box(cfg.key)
            store = {"a/icon.png": b"icon-a", "b/icon.png": b"icon-b", "b/index.html": b"<h1>b</h1>"}
            backup.record_put(root, "tv1", "a/icon.png", b"icon-a")          # PC 가 올린 것은 백업에 있다
            backup.record_put(root, "tv1", "b/icon.png", b"old-icon-b")      # 백업은 예전 버전
            publish_state_h(gh, box, "tv1", store)
            api = ui.Api(root)
            api.state()
            r = api.request_preview({"paths": list(store)})
            asked = [p for id_ in r["ids"] for p in api.preview_jobs[id_]]
            self.assertEqual(sorted(asked), ["b/icon.png", "b/index.html"])   # 백업과 같은 a/icon.png 는 묻지 않음
            # TV 가 보내 준 것처럼 캐시에 넣고, 이후 TV 의 수정 시각만 바뀌어도(내용 같음) 다시 묻지 않는다
            for p in asked:
                api._cache_put(p, store[p], t=1000)
            for id_ in r["ids"]:
                api.preview_jobs.pop(id_, None)
            api.pending_paths.clear()
            for b in gh.matching("relay/tv1/job/"):
                gh.delete_branch(b[0])
            publish_state_h(gh, box, "tv1", store, t=2000)
            api.state()
            self.assertEqual(api.request_preview({"paths": list(store)}), {"ready": True})
            self.assertEqual(gh.matching("relay/tv1/job/"), [])
            # 화면을 열 때의 자동 미리보기(auto): 바뀐 작은 파일은 받고, 큰 파일은 받지 않고 알려만 준다
            store["c/new.png"] = b"new"
            store["c/big.json"] = b"z" * (ui.Api.PREVIEW_AUTO_MAX + 1)
            publish_state_h(gh, box, "tv1", store, t=2000)
            api.state()
            ra = api.request_preview({"paths": list(store), "auto": True})
            self.assertEqual(ra.get("missing"), ["c/big.json"], (ra, api.tree.get("c/big.json")))
            self.assertEqual([p for id_ in ra["ids"] for p in api.preview_jobs[id_]], ["c/new.png"])
            for id_ in ra["ids"]:
                api.preview_jobs.pop(id_, None)
            api.pending_paths.clear()
            for b in gh.matching("relay/tv1/job/"):
                gh.delete_branch(b[0])
            api._cache_put("c/new.png", b"new", t=2000)
            self.assertEqual(api.request_preview({"paths": list(store), "auto": True}), {"ready": False, "missing": ["c/big.json"], "count": 0})
            self.assertEqual(gh.matching("relay/tv1/job/"), [])
            del store["c/new.png"], store["c/big.json"]
            # 내용이 바뀐 파일만 다시 묻는다
            store["b/index.html"] = b"<h1>b2</h1>"
            publish_state_h(gh, box, "tv1", store, t=2000)
            api.state()
            r = api.request_preview({"paths": list(store)})
            self.assertEqual([p for id_ in r["ids"] for p in api.preview_jobs[id_]], ["b/index.html"])
        finally:
            if old is None:
                os.environ.pop("TVRELAY_GITHUB_API", None)
            else:
                os.environ["TVRELAY_GITHUB_API"] = old
            fake.close()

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

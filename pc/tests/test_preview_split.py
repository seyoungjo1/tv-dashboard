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


def publish_state_h(gh, box, tv, store, t=1000, caps=None):
    """TV 처럼 파일마다 버전(h = SHA-256)·수정 시각(t)을 실어 상태를 올린다. caps=["get-lane"] = TV 앱 1.11.4 (받기 줄)"""
    tree = [{"p": p, "s": len(b), "t": t, "h": hashlib.sha256(b).hexdigest()} for p, b in store.items()]
    st = {"v": 1, "time": int(time.time() * 1000), "tree": tree}
    if caps is not None:
        st["caps"] = caps
    m = box.seal(json.dumps(st).encode(), aad(tv, "state", "state", "m"))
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
                self.assertLessEqual(len(paths), ui.Api.PREVIEW_JOB_FILES)
                if len(paths) > 1:                                          # 혼자서 큰 파일은 한 작업에 하나
                    self.assertLessEqual(sum(len(store[p]) for p in paths), ui.Api.PREVIEW_JOB_MAX)
                for p in paths:
                    sizes[p] = id_
            self.assertEqual([j["id"] for j in r["jobs"]], r["ids"])        # 진행 표시: 작업마다 파일 수·크기
            self.assertEqual(sum(j["count"] for j in r["jobs"]), len(store) - 1)
            self.assertEqual(sum(j["bytes"] for j in r["jobs"]), sum(len(b) for p, b in store.items() if p != "a/huge.mp4"))
            self.assertEqual(r["ahead"], 0)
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


class PreviewCollectTest(unittest.TestCase):
    def test_restart_does_not_rerequest_and_results_are_collected(self):
        """프로그램을 다시 시작해도 TV 가 받고 있는 파일을 또 요청하지 않고, 화면이 기다리지 않아도 결과를 받아 캐시에 넣는다"""
        from .test_relay import fake_tv_process
        fake = FakeGitHub()
        old = os.environ.get("TVRELAY_GITHUB_API")
        os.environ["TVRELAY_GITHUB_API"] = fake.base
        try:
            root = Path(tempfile.mkdtemp())
            cfg = config.setup("tok", "o/relay", "tv1", root)
            gh = GitHub(cfg.repo, cfg.token, base=fake.base)
            box = Box(cfg.key)
            store = {"a/icon.png": b"icon-a", "a/index.html": b"<h1>a</h1>"}
            publish_state_h(gh, box, "tv1", store)
            api = ui.Api(root)
            api.state()
            r = api.request_preview({"paths": list(store), "auto": True})
            self.assertEqual(len(r["ids"]), 1)
            api2 = ui.Api(root)                                   # 다시 시작
            api2.state()
            r2 = api2.request_preview({"paths": list(store), "auto": True})
            self.assertEqual(r2["ids"], r["ids"])                 # 같은 작업을 기다린다 (새로 요청하지 않음)
            self.assertEqual(len(gh.matching("relay/tv1/job/")), 1)
            self.assertEqual(api2.collect_previews(), 0)           # TV 가 아직
            fake_tv_process(gh, box, "tv1", store)
            api2.relay()._res = None
            self.assertEqual(api2.collect_previews(), 1)           # 화면 없이 받아 둠
            self.assertEqual(gh.matching("relay/tv1/res/"), [])
            self.assertEqual(api2.request_preview({"paths": list(store), "auto": True}), {"ready": True})
            a3 = ui.Api(root)
            a3._cur_tv()
            self.assertEqual(a3.preview_jobs, {})                 # 기록도 비워짐
            self.assertEqual(api2.result(r["ids"][0]).get("cached"), True)
        finally:
            if old is None:
                os.environ.pop("TVRELAY_GITHUB_API", None)
            else:
                os.environ["TVRELAY_GITHUB_API"] = old
            fake.close()



class GetLaneTest(unittest.TestCase):
    def test_preview_uses_get_lane_and_uploads_do_not_wait(self):
        """TV 가 받기 줄을 알면(1.11.4) 미리보기 받기는 relay/<tv>/get/ 으로 — TV 가 그것을 올리는 동안에도 업로드는 바로 반영된다.
        모르는 TV(1.11.3 이하)에는 예전처럼 업로드 줄(job)로"""
        from .test_relay import fake_tv_process
        fake = FakeGitHub()
        old = os.environ.get("TVRELAY_GITHUB_API")
        os.environ["TVRELAY_GITHUB_API"] = fake.base
        try:
            root = Path(tempfile.mkdtemp())
            cfg = config.setup("tok", "o/relay", "tv1", root)
            gh = GitHub(cfg.repo, cfg.token, base=fake.base)
            box = Box(cfg.key)
            store = {"a/icon.png": b"icon-a", "a/index.html": b"<h1>a</h1>"}
            publish_state_h(gh, box, "tv1", store)                       # 옛 TV: caps 없음
            api = ui.Api(root)
            api.state()
            r = api.request_preview({"paths": ["a/icon.png"], "auto": True})
            self.assertEqual([b.rsplit("/", 1)[-1] for b, _ in gh.matching("relay/tv1/job/")], r["ids"])
            self.assertEqual(gh.matching("relay/tv1/get/"), [])
            api.reset_jobs({})
            publish_state_h(gh, box, "tv1", store, caps=["get-lane"])      # 새 TV
            api.state()
            r = api.request_preview({"paths": ["a/index.html"], "auto": True})
            self.assertEqual([b.rsplit("/", 1)[-1] for b, _ in gh.matching("relay/tv1/get/")], r["ids"])
            sid = api.put_stage(b"new")["id"]
            s = api.send({"ops": [{"op": "put", "path": "a/new.txt", "stage": sid}]})
            fake_tv_process(gh, box, "tv1", store, lanes=("job",))         # 받기 줄이 아직 끝나지 않았어도 업로드는 반영
            self.assertEqual(store["a/new.txt"], b"new")
            self.assertTrue(api.result(s["id"])["ok"])
            self.assertEqual(api.relay().pending(lanes=ui.LANES), r["ids"])
            self.assertEqual(api.reset_jobs({})["removed"], 1)              # [업로드 초기화]는 받기 줄도 비운다
            self.assertEqual(gh.matching("relay/tv1/get/"), [])
        finally:
            if old is None:
                os.environ.pop("TVRELAY_GITHUB_API", None)
            else:
                os.environ["TVRELAY_GITHUB_API"] = old
            fake.close()


class CacheMetaTest(unittest.TestCase):
    def test_concurrent_cache_puts_keep_every_entry(self):
        """결과가 동시에 여러 개 들어와도 캐시 기록이 서로 지우지 않는다 (예전에는 기록이 통째로 날아가 매번 다시 받았다)"""
        import threading
        root = Path(tempfile.mkdtemp())
        config.setup("tok", "o/relay", "tv1", root)
        api = ui.Api(root)
        api._cur_tv()
        api.preview.mkdir(parents=True, exist_ok=True)
        def put(k):
            for i in range(40):
                api._cache_put("f%d/%d.png" % (k, i), b"x" * (i + 1), t=i)
        ts = [threading.Thread(target=put, args=(k,)) for k in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        meta = json.loads(api._meta_path().read_text(encoding="utf-8"))
        self.assertEqual(len(meta), 240)
        self.assertEqual(ui.Api(root)._meta_path().exists(), True)
        # 깨진 기록 파일(예전 버전이 쓰다 만 것)은 비우지 않고 사본에서 되살린다
        api._meta_path().write_text('{"f0/1.png": {"t"', encoding="utf-8")
        api2 = ui.Api(root)
        api2._cur_tv()
        self.assertEqual(len(api2._meta()), 240)

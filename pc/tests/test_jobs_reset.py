"""[업로드 초기화] — TV 가 맨 앞 작업에서 막혀 우편함이 쌓였을 때 PC 가 우편함을 비우고, 다시 올리면 건너뛰지 않고 보낸다"""
import os
import tempfile
import unittest
from pathlib import Path

from tvrelay import config, groups, ui, versions
from tvrelay.crypto import Box
from tvrelay.github import GitHub

from .fake_github import FakeGitHub
from .test_groups_flow import publish_state
from .test_relay import fake_tv_process


class JobsResetTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeGitHub()
        self.old = os.environ.get("TVRELAY_GITHUB_API")
        os.environ["TVRELAY_GITHUB_API"] = self.fake.base

    def tearDown(self):
        if self.old is None:
            os.environ.pop("TVRELAY_GITHUB_API", None)
        else:
            os.environ["TVRELAY_GITHUB_API"] = self.old
        self.fake.close()

    def test_reset_clears_mailbox_and_allows_resend(self):
        root = Path(tempfile.mkdtemp())
        config.setup("tok", "o/relay", "main1", root)
        config.add_tv("sub1", root); config.add_tv("other", root); config.select_tv("main1", root)
        cfg = config.load(root)
        gh = GitHub(cfg.repo, cfg.token, base=self.fake.base)
        box = Box(cfg.key)
        groups.save(root, [groups.norm({"name": "오산", "main": "main1", "followers": ["sub1"]})])
        stores = {"main1": {"원가": b"old"}, "sub1": {}, "other": {}}
        for tv, st in stores.items():
            publish_state(gh, box, tv, st)
        api = ui.Api(root)

        # TV 가 가져가지 않는 동안 여러 작업이 쌓인다 (삭제 · 올리기) — 따르는 TV 우편함에도
        r1 = api.send({"ops": [{"op": "delete", "path": "원가", "recursive": True}]})
        r2 = api.send({"ops": [{"op": "put", "path": "b팀/index.html", "stage": api.put_stage(b"<h1>B</h1>")["id"]}]})
        Relay_other = ui.Relay(cfg.with_tv("other"))           # 그룹 밖 TV 의 작업은 건드리지 않는다
        Relay_other.submit(ui.Job().op("reload"))
        self.assertEqual(len(gh.matching("relay/main1/job/")), 2)
        self.assertEqual(len(gh.matching("relay/sub1/job/")), 2)
        self.assertIn("b팀/index.html", api.queued)

        out = api.reset_jobs({"group": True})
        self.assertEqual(out["removed"], 4)
        self.assertEqual(out["tvs"], {"main1": 2, "sub1": 2})
        self.assertEqual(sorted(out["ids"]), sorted([r1["id"], r2["id"]]))
        self.assertEqual(gh.matching("relay/main1/job/"), [])
        self.assertEqual(gh.matching("relay/sub1/job/"), [])
        self.assertEqual(len(gh.matching("relay/other/job/")), 1)
        self.assertEqual(api.queued, {})
        self.assertNotIn("b팀/index.html", versions.load(root, "main1"))

        # 같은 파일을 다시 올리면 '이미 보냄' 으로 건너뛰지 않고 보낸다 · 같은 삭제도 '방금 보냄' 으로 막히지 않는다
        r3 = api.send({"ops": [{"op": "put", "path": "b팀/index.html", "stage": api.put_stage(b"<h1>B</h1>")["id"]}]})
        self.assertTrue(r3["id"], r3)
        self.assertEqual(r3["skipped"], [])
        r4 = api.send({"ops": [{"op": "delete", "path": "원가", "recursive": True}]})
        self.assertFalse(r4.get("duplicate"), r4)
        fake_tv_process(gh, box, "main1", stores["main1"])
        self.assertEqual(stores["main1"], {"b팀/index.html": b"<h1>B</h1>"})

        # 따르는 TV 만 아직 안 가져간 것(다시 보낸 2개) → 그것만 지운다 · 지금 TV 는 비어 있어도 괜찮다
        self.assertEqual(api.reset_jobs({})["tvs"], {"main1": 0, "sub1": 2})
        self.assertEqual(api.reset_jobs({"group": False})["tvs"], {"main1": 0})


if __name__ == "__main__":
    unittest.main()

"""1.11.6: [업로드 초기화]가 따로 도는 자동 업로드 bat 의 보내기도 멈추는지 · bat 이 큰 파일을 막는지 · 파일마다 따로 보내는지."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from tvrelay import config, syncbat
from tvrelay.crypto import Box
from tvrelay.github import GitHub
from tvrelay.relay import CHUNK, Cancelled, Job, Relay

from .fake_github import FakeGitHub
from .test_relay import fake_tv_process


class ResetCancelTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeGitHub()
        self.root = Path(tempfile.mkdtemp())
        self.cfg = config.setup("tok", "o/relay", "osan", self.root)
        self.gh = GitHub(self.cfg.repo, self.cfg.token, base=self.fake.base)
        self.relay = Relay(self.cfg, self.gh)
        self.relay.reset_marker = config.tv_dir(self.root, "osan") / "reset-at"
        self.relay.reset_marker.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.fake.close()

    def test_chunk_is_small(self):
        # GitHub 은 요청 하나가 1분 남짓 넘으면 거절 — TV 속도(초당 40KB)로 1분 안에 끝나는 크기
        self.assertLessEqual(CHUNK, 1024 * 1024)

    def test_reset_during_submit_cancels_and_leaves_no_job(self):
        data = b"x" * (CHUNK * 6)
        seen = []

        def progress(i, n):
            seen.append(i)
            if i == 2:                                   # 보내는 도중 초기화
                time.sleep(0.02)
                self.relay.reset_marker.write_text("now", encoding="utf-8")

        with self.assertRaises(Cancelled):
            self.relay.submit(Job().put("main/big.mp4", data), progress=progress)
        self.assertLess(max(seen), 6)                    # 남은 조각은 올리지 않았다
        self.assertEqual(self.relay.pending(), [])       # 우편함에 작업이 생기지 않았다

    def test_submit_started_after_reset_goes_through(self):
        self.relay.reset_marker.write_text("old", encoding="utf-8")
        time.sleep(0.02)
        id_ = self.relay.submit(Job().put("main/a.txt", b"a"))
        self.assertEqual(self.relay.pending(), [id_])

    def test_bat_refuses_too_big(self):
        src = Path(tempfile.mkdtemp())
        (src / "small.txt").write_bytes(b"s")
        (src / "huge.mp4").write_bytes(b"0" * 2048)
        old = syncbat.RUN_MAX
        syncbat.RUN_MAX = 1024
        try:
            out: list[str] = []
            rc = syncbat.run(self.root, self.relay, src, "원가", wait=0, echo=out.append)
        finally:
            syncbat.RUN_MAX = old
        self.assertEqual(rc, 4)
        self.assertEqual(self.relay.pending(), [])       # 아무것도 보내지 않음
        self.assertTrue(any("huge.mp4" in x for x in out))

    def test_bat_sends_each_file_separately(self):
        src = Path(tempfile.mkdtemp())
        for n in ("a.txt", "b.txt", "c.txt"):
            (src / n).write_bytes(n.encode())
        out: list[str] = []
        rc = syncbat.run(self.root, self.relay, src, "원가", wait=0, echo=out.append)
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.relay.pending()), 3)   # 파일마다 작업 하나
        store: dict[str, bytes] = {}
        fake_tv_process(self.gh, Box(self.cfg.key), "osan", store)
        self.assertEqual(sorted(store), ["원가/a.txt", "원가/b.txt", "원가/c.txt"])

    def test_bat_stops_on_reset(self):
        src = Path(tempfile.mkdtemp())
        for n in ("a.txt", "b.txt", "c.txt"):
            (src / n).write_bytes(n.encode())
        real = self.relay.submit
        count = [0]

        def submit(job, *a, **k):
            count[0] += 1
            if count[0] == 2:                            # 두 번째 파일을 보내는 중에 초기화
                self.relay.reset_marker.write_text("now", encoding="utf-8")
                raise Cancelled("업로드 초기화로 취소됨")
            return real(job, *a, **k)

        self.relay.submit = submit
        out: list[str] = []
        rc = syncbat.run(self.root, self.relay, src, "원가", wait=0, echo=out.append)
        self.assertEqual(rc, 5)
        self.assertEqual(len(self.relay.pending()), 1)   # 첫 파일만, 나머지는 보내지 않음
        self.assertTrue(any("초기화로 멈췄습니다" in x for x in out))


if __name__ == "__main__":
    unittest.main()


class TimelineTest(unittest.TestCase):
    def test_timeline_from_tv_timing(self):
        from tvrelay.ui import Api
        sent_ms = 1797226842756
        r = {"ok": True, "timing": {"start": sent_ms + 348_000, "applied": sent_ms + 359_000, "bytes": 473710, "app": "1.11.6"}}
        tl = Api.timeline("%d-abcdef" % sent_ms, r, now=sent_ms / 1000 + 365)
        self.assertAlmostEqual(tl["wait"], 348, places=1)        # 보내고 TV 가 가져가기까지
        self.assertAlmostEqual(tl["work"], 11, places=1)         # TV 가 받고 반영하기까지
        self.assertAlmostEqual(tl["kbps"], 473710 / 1024 / 11, places=1)
        text = Api.timeline_text(tl)
        self.assertIn("대기 5분 48초", text)
        self.assertIn("받기·쓰기 11초", text)
        self.assertIn("초당 42KB", text)

    def test_timeline_old_tv(self):
        from tvrelay.ui import Api
        tl = Api.timeline("1797226842756-abcdef", {"ok": True}, now=1797226842.756 + 90)
        self.assertIn("단계별 시간 없음", Api.timeline_text(tl))

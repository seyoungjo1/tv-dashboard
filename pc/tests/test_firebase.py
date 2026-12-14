"""Firebase 중계 시험 (가짜 Firebase). TV 쪽은 TV 앱(RelayClient.kt)과 같은 순서로 흉내 낸다:
목록 → 묶음 열기 → 조각 풀기 → 결과 올리기 → 작업 이름표 지우기."""
from __future__ import annotations

import hashlib
import json
import os
import time
import unittest
from unittest import mock

from tests.fake_firebase import FakeFirebase
from tests.fake_github import FakeGitHub
from tvrelay import firebase, relay
from tvrelay.config import RelayConfig
from tvrelay.crypto import Box, aad, new_key
from tvrelay.github import GitHub
from tvrelay.relay import Job, Relay


def tv_process(store, box: Box, tv: str, lane: str = "job") -> list[dict]:
    """TV 흉내: 줄의 작업을 모두 처리하고 결과를 올린 뒤 작업을 지운다. 돌려주는 값: 받은 파일 [{path, data}]"""
    got = []
    for branch, cid in store.matching("relay/%s/%s/" % (tv, lane)):
        id_ = branch.rsplit("/", 1)[-1]
        files = store.commit_files(cid)
        man = json.loads(box.open(store.blob(files["m"]), aad(tv, "job", id_, "m")))
        results = []
        for op in man["ops"]:
            if op["op"] == "put":
                data = b"".join(box.open(store.blob(files[n]), aad(tv, "job", id_, n)) for n in op["chunks"])
                assert hashlib.sha256(data).hexdigest() == op["sha256"]
                got.append({"path": op["path"], "data": data})
            results.append({"op": op["op"], "path": op.get("path", ""), "ok": True})
        res = {"v": 1, "id": id_, "ok": True, "results": results, "time": int(time.time() * 1000)}
        m = store.create_blob(box.seal(json.dumps(res).encode(), aad(tv, "res", id_, "m")))
        store.create_branch("relay/%s/res/%s" % (tv, id_), store.create_orphan_commit_of_blobs({"m": m}, "res"))
        store.delete_branch(branch)
    return got


def publish_state(store, box: Box, tv: str) -> None:
    st = {"v": 1, "time": int(time.time() * 1000), "tree": [], "interval": 10}
    c = store.create_orphan_commit({"m": box.seal(json.dumps(st).encode(), aad(tv, "state", "state", "m"))}, "state")
    store.create_branch("relay/%s/state" % tv, c)


class FireBase(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeFirebase()
        self.env = mock.patch.dict(os.environ, self.fake.env())
        self.env.start()
        firebase._SHARED.clear()
        relay._ON_FIRE.clear()
        self.key = new_key()
        self.cfg = RelayConfig("o/relay", "tv1", self.key, "")
        self.box = Box(self.key)

    def tearDown(self) -> None:
        self.env.stop()
        self.fake.close()


class FireRelayTest(FireBase):
    def test_upload_big_file_in_chunks_then_everything_is_deleted(self) -> None:
        store = firebase.Fire(self.key)
        r = Relay(self.cfg, gh=store)
        data = os.urandom(5 * 1024 * 1024 + 123)            # 동영상처럼 큰 파일 → 960KB 조각 6개
        id_ = r.submit(Job().put("main/v.mp4", data))
        self.assertEqual(r.pending(), [id_])
        got = tv_process(store, self.box, "tv1")
        self.assertEqual(got[0]["data"], data)
        self.assertEqual(r.pending(), [])
        res = r.result(id_)
        self.assertTrue(res["ok"])
        # 작업·결과를 다 가져간 뒤: 이 상자에 문서가 하나도 남지 않는다 (조각까지 지워짐)
        self.assertEqual(self.fake.box_docs(store.box), [])

    def test_box_is_43_chars_and_differs_by_key(self) -> None:
        a, b = firebase.box_of(self.key), firebase.box_of(new_key())
        self.assertEqual(len(a), 43)
        self.assertNotEqual(a, b)

    def test_cancel_removes_job_and_its_chunks(self) -> None:
        store = firebase.Fire(self.key)
        r = Relay(self.cfg, gh=store)
        id_ = r.submit(Job().put("main/a.png", os.urandom(2_500_000)))
        self.assertTrue(self.fake.box_docs(store.box))
        r.cancel(id_)
        self.assertEqual(r.pending(), [])
        self.assertEqual(self.fake.box_docs(store.box), [])

    def test_unchanged_list_costs_no_firestore_reads(self) -> None:
        store = firebase.Fire(self.key)
        r = Relay(self.cfg, gh=store)
        r.submit(Job().put("main/a.txt", b"hi"))
        r.pending()
        before = self.fake.reads
        for _ in range(5):
            time.sleep(0.4)
            r.pending()
            r.finished(max_age=0)
            r.result("1700000000000-abcdef")             # 아직 없는 결과 확인도 읽기 없이
        self.assertLessEqual(self.fake.reads - before, 1)

    def test_expired_token_is_refreshed(self) -> None:
        store = firebase.Fire(self.key)
        r = Relay(self.cfg, gh=store)
        r.submit(Job().put("main/a.txt", b"hi"))
        self.fake.expire_all = True
        r.submit(Job().put("main/b.txt", b"yo"))
        self.assertEqual(len(r.pending()), 2)
        self.assertEqual(self.fake.signups, 1)            # 새로 가입하지 않고 새로 고침 토큰으로

    def test_doc_over_1mib_is_refused_by_fake_like_firestore(self) -> None:
        store = firebase.Fire(self.key)
        with self.assertRaises(ValueError):
            store.create_blob(os.urandom(1_100_000))

    def test_sweep_deletes_old_refs_and_orphan_chunks(self) -> None:
        store = firebase.Fire(self.key)
        r = Relay(self.cfg, gh=store)
        r.submit(Job().put("main/a.txt", b"x" * 10))
        store.create_blob(b"orphan")                      # 보내다 끊긴 조각
        publish_state(store, self.box, "tv1")
        gone = relay.sweep(store, now=time.time() + 2 * 86400)
        self.assertEqual(len(gone), 1)
        left = self.fake.box_docs(store.box)
        self.assertTrue(left and all("/r/relay~tv1~state" in d or "/c/" in d or "/o/" in d for d in left))
        self.assertTrue(any("relay~tv1~state" in d for d in left))   # 상태는 남긴다
        self.assertEqual(len([d for d in left if "/o/" in d]), 1)      # 상태 조각 1개만

    def test_pair_through_firebase(self) -> None:
        branch = relay.pair(self.cfg, "K7QM-4PXD")
        self.assertFalse(relay.pair_done(self.cfg, branch))
        pid, k = relay.pair_secrets("K7QM-4PXD")
        import base64
        st = firebase.Fire(self.key)
        sealed = st.pair_get(pid)
        info = json.loads(Box(base64.urlsafe_b64encode(k).decode().rstrip("=")).open(sealed, ("pair/%s/m" % pid).encode()))
        self.assertEqual(info["key"], self.key)
        self.assertTrue(info["fb"])
        st.pair_delete(pid)                               # TV 가 가져감
        self.assertTrue(relay.pair_done(self.cfg, branch))


class DualTest(FireBase):
    def setUp(self) -> None:
        super().setUp()
        self.gh_fake = FakeGitHub()
        self.cfg = RelayConfig("o/relay", "tv1", self.key, "tok")
        self.genv = mock.patch.dict(os.environ, {"TVRELAY_GITHUB_API": self.gh_fake.base})
        self.genv.start()

    def tearDown(self) -> None:
        self.genv.stop()
        self.gh_fake.close()
        super().tearDown()

    def test_old_tv_gets_github_then_new_tv_gets_firebase(self) -> None:
        gh = GitHub("o/relay", "tok", base=self.gh_fake.base)
        fire = firebase.Fire(self.key)
        # TV 가 아직 1.11 (Firebase 에 상태 없음) → GitHub 로 보낸다
        r = Relay(self.cfg)
        id1 = r.submit(Job().put("main/a.txt", b"one"))
        self.assertEqual([b for b, _ in gh.matching("relay/tv1/job/")], ["relay/tv1/job/" + id1])
        self.assertEqual(fire.matching("relay/tv1/job/"), [])
        # TV 1.12 로 바뀜: Firebase 에 상태를 올린다 → 이제 Firebase 로. 예전 GitHub 작업의 결과도 읽힌다
        tv_process(gh, self.box, "tv1")
        publish_state(fire, self.box, "tv1")
        relay._ON_FIRE.clear()
        r2 = Relay(self.cfg)
        id2 = r2.submit(Job().put("main/b.txt", b"two"))
        self.assertEqual([b for b, _ in fire.matching("relay/tv1/job/")], ["relay/tv1/job/" + id2])
        self.assertTrue(r2.result(id1)["ok"])             # GitHub 에 있던 결과
        tv_process(fire, self.box, "tv1")
        time.sleep(1.6)                                   # 다른 쪽(TV)이 울린 종은 1.5초 안에 본다
        self.assertTrue(r2.result(id2)["ok"])             # Firebase 결과
        self.assertEqual(gh.matching("relay/tv1/res/"), [])

    def test_firebase_down_falls_back_to_github(self) -> None:
        with mock.patch.dict(os.environ, {"TVRELAY_FB_FS": "http://127.0.0.1:9", "TVRELAY_FB_DB": "http://127.0.0.1:9"}):
            firebase._SHARED.clear()
            r = Relay(self.cfg)
            self.assertIsInstance(r.gh, firebase.Dual)
            self.assertIs(r.gh.primary, r.gh.github)


if __name__ == "__main__":
    unittest.main()

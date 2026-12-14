#!/usr/bin/env python3
"""Firebase 중계 종단 시험 — 실제 TV 앱(에뮬레이터의 디버그 APK) ↔ Firebase 에뮬레이터(같은 러너) ↔ 실제 PC 프로그램(pc/tvrelay).

  1) TV 연결 코드로 연결 (Firebase p/<id> — GitHub 없이)
  2) 글자(공지) · 사진(1MB 넘는 것 → PC 가 줄여서) · 큰 파일(조각 여러 개) 올리기 → TV 파일 확인 (크기 · SHA-256)
  3) 받기 줄(get)로 TV 파일 내려받기 · 보낸 뒤 TV 가 반영하기까지 걸린 시간
  4) 직원 업로드 도구 (도구 전용 상자) → TV 반영
  5) 다 끝난 뒤 Firebase 에 남은 것: TV 상태 하나뿐 (작업·결과·조각은 모두 지워짐)
  6) 보안 규칙: 로그인 없이 · 상자 이름이 틀리면 거절
사용: python3 emu_relay_test.py <결과 폴더>   (Firebase 에뮬레이터가 127.0.0.1:9099/8080/9000 에 떠 있어야 함)
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "pc"))
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "emu-out/relay")
OUT.mkdir(parents=True, exist_ok=True)
PKG = "com.seyoungjo.tvdashboard.debug"
PROJECT = "demo-tvrelay"
NS = PROJECT + "-default-rtdb"
HOST_EP = {"auth": "http://127.0.0.1:9099/identitytoolkit.googleapis.com", "token": "http://127.0.0.1:9099/securetoken.googleapis.com",
           "fs": "http://127.0.0.1:8080", "db": "http://127.0.0.1:9000", "ns": NS, "project": PROJECT, "key": "fake-api-key"}
TV_EP = {k: v.replace("127.0.0.1", "10.0.2.2") for k, v in HOST_EP.items()}
os.environ.update({"TVRELAY_FIREBASE": "1", "TVRELAY_FB_AUTH": HOST_EP["auth"], "TVRELAY_FB_TOKEN": HOST_EP["token"],
                   "TVRELAY_FB_FS": HOST_EP["fs"], "TVRELAY_FB_DB": HOST_EP["db"], "TVRELAY_FB_NS": NS,
                   "TVRELAY_FB_PROJECT": PROJECT, "TVRELAY_FB_KEY": HOST_EP["key"]})

from tvrelay import config, firebase, grants, photo, relay  # noqa: E402
from tvrelay.crypto import Box, aad  # noqa: E402
from tvrelay.relay import Job, Relay  # noqa: E402

fails: list[str] = []
report: list[str] = []


def say(s: str) -> None:
    print(s, flush=True)
    report.append(s)


def check(ok: bool, what: str) -> None:
    say(("  ✔ " if ok else "  ✘ ") + what)
    if not ok:
        fails.append(what)


def sh(cmd: str, check_rc: bool = True) -> str:
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if check_rc and r.returncode != 0:
        raise RuntimeError(f"{cmd}\n{r.stdout}\n{r.stderr}")
    return r.stdout


def prefs_xml() -> str:
    return sh(f"adb shell run-as {PKG} cat shared_prefs/{PKG}_preferences.xml", check_rc=False)


def put_prefs(extra: dict[str, str], remove: tuple[str, ...] = ()) -> None:
    x = prefs_xml()
    if "<map" not in x:
        x = '<?xml version="1.0" encoding="utf-8" standalone="yes" ?>\n<map>\n</map>\n'
    for k in list(extra) + list(remove):
        x = re.sub(r'\s*<(string|boolean|int|long)[^>]*name="%s"[^>]*?(/>|>.*?</\1>)' % re.escape(k), "", x, flags=re.S)
    esc = lambda v: v.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    add = "".join('\n<string name="%s">%s</string>' % (k, esc(v)) for k, v in extra.items())
    x = x.replace("</map>", add + "\n</map>")
    tmp = Path(tempfile.mkdtemp()) / "p.xml"
    tmp.write_text(x, encoding="utf-8")
    sh(f"adb push {tmp} /data/local/tmp/p.xml")
    sh("adb shell chmod 644 /data/local/tmp/p.xml")
    sh(f"adb shell run-as {PKG} cp /data/local/tmp/p.xml shared_prefs/{PKG}_preferences.xml")


def tv_root() -> str:
    return f"/sdcard/Android/data/{PKG}/files/자료"


def tv_sha(path: str) -> str:
    out = sh(f"adb shell sha256sum '{tv_root()}/{path}'", check_rc=False).strip()
    return out.split()[0] if out else ""


def admin_list(box: str, coll: str) -> list[str]:
    """에뮬레이터 관리자 권한(Bearer owner)으로 상자 안 문서 목록 — 규칙과 상관없이 실제로 남은 것"""
    url = "%s/v1/projects/%s/databases/(default)/documents/b/%s/%s?pageSize=300" % (HOST_EP["fs"], PROJECT, box, coll)
    req = urllib.request.Request(url, headers={"Authorization": "Bearer owner"})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read() or b"{}")
    return [x["name"].rsplit("/", 1)[-1] for x in d.get("documents", [])]


def wait(fn, timeout: float, step: float = 1.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return None


def main() -> None:
    say("== Firebase 중계 종단 시험 ==")
    # 0) TV 앱: Firebase 주소를 에뮬레이터로 (디버그 앱만), 연결은 비운 채로 시작
    sh(f"adb shell am force-stop {PKG}")
    put_prefs({"fb_ep": json.dumps(TV_EP)}, remove=("relay_key", "relay_token", "relay_fb", "pair_code", "relay_tv"))
    sh(f"adb shell am start -W -n {PKG}/com.seyoungjo.tvdashboard.ui.MainActivity >/dev/null", check_rc=False)
    code = wait(lambda: (re.search(r'name="pair_code">([A-Z0-9]{8})<', prefs_xml()) or [None, None])[1], 60)
    check(bool(code), "TV 가 연결 코드를 만듦 (%s)" % code)
    if not code:
        return

    # 1) 연결 코드로 연결 — PC 프로그램(GitHub 토큰 없음)
    root = Path(tempfile.mkdtemp())
    cfg = config.setup("", "o/relay", "emu", root)
    t0 = time.time()
    handle = relay.pair(cfg, code)
    done = wait(lambda: relay.pair_done(cfg, handle), 90, 2)
    check(bool(done), "연결 코드로 연결됨 (Firebase, %.0f초)" % (time.time() - t0))
    r = Relay(cfg)
    check(isinstance(r.gh, firebase.Fire), "PC 는 Firebase 로 보냄 (토큰 없음)")
    st = wait(lambda: r.state(), 90, 2)
    check(bool(st), "TV 상태가 Firebase 에 올라옴")
    if not st:
        return
    check("firebase" in (st.get("caps") or []), "TV 가 Firebase 중계를 알림 (caps)")
    box = firebase.box_of(cfg.key)

    def send(job: Job, lane: str = "job", timeout: float = 180) -> tuple[dict | None, float]:
        t = time.time()
        id_ = r.submit(job, lane=lane)
        res = r.wait(id_, timeout=timeout, poll=1)
        return res, time.time() - t

    # 2-a) 글자 (공지)
    text = "에뮬레이터 Firebase 공지 1\n둘째 줄\n".encode()
    res, dt = send(Job().put("main/공지.txt", text))
    check(bool(res and res.get("ok")), "글자(공지.txt) 반영 — %.1f초" % dt)
    check(tv_sha("main/공지.txt") == hashlib.sha256(text).hexdigest(), "TV 의 공지.txt 내용 일치")
    check(dt < 30, "글자 반영까지 30초 안 (%.1f초)" % dt)

    # 2-b) 사진: 1MB 넘는 사진 → PC 가 1MB 이하로 줄여 보냄
    from PIL import Image
    b = io.BytesIO()
    Image.frombytes("RGB", (3000, 2000), os.urandom(3000 * 2000 * 3)).save(b, "JPEG", quality=95)
    raw = b.getvalue()
    small = photo.prepare("fb_photo.jpg", raw, echo=say)
    check(len(raw) > 1_000_000 >= len(small), "사진 %.1fMB → %.0fKB" % (len(raw) / 1048576, len(small) / 1024))
    res, dt = send(Job().put("main/fb_photo.jpg", small))
    check(bool(res and res.get("ok")), "사진 반영 — %.1f초" % dt)
    check(tv_sha("main/fb_photo.jpg") == hashlib.sha256(small).hexdigest(), "TV 의 사진 내용 일치")

    # 2-c) 큰 파일 (동영상처럼): 조각 5개
    big = os.urandom(4 * 1024 * 1024 + 4321)
    res, dt = send(Job().put("emu/fb_big.bin", big), timeout=300)
    check(bool(res and res.get("ok")), "큰 파일 4MB (조각 %d개) 반영 — %.1f초" % (-(-len(big) // relay.CHUNK), dt))
    check(tv_sha("emu/fb_big.bin") == hashlib.sha256(big).hexdigest(), "TV 의 큰 파일 내용 일치")

    # 3) 받기 줄: TV 파일 내려받기
    res, dt = send(Job().op("get", path="emu/fb_big.bin"), lane="get", timeout=300)
    got = ((res or {}).get("results") or [{}])[0].get("data")
    check(got == big, "받기 줄로 TV 파일 내려받기 일치 — %.1f초" % dt)

    # 3-b) 받기 진행: TV 가 조각을 올릴 때마다 Realtime DB 에 진행을 적는다 (PC 화면 막대) — 다 끝나면 지운다
    seen = []
    t = time.time()
    gid_ = r.submit(Job().op("get", path="emu/fb_big.bin"), lane="get")
    res = None
    sh("adb logcat -c", check_rc=False)
    n = 0
    while time.time() - t < 180 and res is None:
        pr = r.progress(max_age=0).get(gid_)   # 시험에선 기억 없이 바로 읽는다 (조각 9개가 2초 안에 끝남)
        if pr and (not seen or seen[-1][1] != pr):
            seen.append((round(time.time() - t, 2), pr))
        n += 1
        if n % 5 == 0:
            res = r.result(gid_)
        time.sleep(0.05)
    print("    진행 기록:", seen[:12])
    ok = bool(seen) and seen[-1][1][1] == len(big)
    check(ok, "받기 진행이 보임 (%d번, 마지막 %s)" % (len(seen), seen[-1] if seen else None))
    if not ok:
        print(sh("adb logcat -d -s FireStore:* RelayWorker:* RelayClient:*", check_rc=False)[-3000:])
    time.sleep(1.6)
    check(gid_ not in r.progress(), "받기가 끝나면 진행 기록이 지워짐")

    # 3-c) 미리보기용 그림: TV 가 줄여 보낸다 (원본 6.7MB 사진을 TV 에 두고 preview=1600 으로 받기)
    res, dt = send(Job().put("emu/fb_raw.jpg", raw), timeout=300)
    check(bool(res and res.get("ok")), "원본 사진 %.1fMB TV 에 두기" % (len(raw) / 1048576))
    res, dt = send(Job().op("get", path="emu/fb_raw.jpg", preview=1600), lane="get", timeout=300)
    item = ((res or {}).get("results") or [{}])[0]
    th = item.get("data") or b""
    ok = False
    try:
        im = Image.open(io.BytesIO(th)); ok = max(im.size) <= 1600
    except Exception:
        pass
    check(bool(item.get("thumb")) and ok and len(th) < len(raw) * 0.6,      # 시험 사진은 잡음이라 덜 줄어든다 (실제 사진은 훨씬 작아짐)
          "미리보기 그림을 줄여 받음 — %.1fMB → %dKB, %.1f초" % (len(raw) / 1048576, len(th) // 1024, dt))
    res, dt = send(Job().op("get", path="emu/fb_raw.jpg"), lane="get", timeout=300)
    item = ((res or {}).get("results") or [{}])[0]
    check(item.get("data") == raw and not item.get("thumb"), "다운로드(preview 없음)는 원본 그대로")

    # 4) 직원 업로드 도구 (도구 전용 상자)
    g = grants.new_grant("emu")
    gjob = Job()
    gjob.ops.append(grants.grant_op(g))                      # grant 작업에는 'name' 이 들어 있어 Job.op(name=…) 로는 못 넣는다
    res, dt = send(gjob)
    check(bool(res and res.get("ok")), "직원 도구 등록 — %.1f초" % dt)
    gbox = firebase.box_of(g["key"])
    gst = firebase.Fire(g["key"])
    gb = Box(g["key"])
    uid = relay.new_id()
    kind = "up/" + g["gid"]
    data = json.dumps({"rows": [1, 2, 3]}).encode()
    man = {"v": 1, "id": uid, "created": int(time.time() * 1000), "ops": [
        {"op": "put", "path": "emu/tool.json", "chunks": ["d0"], "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "overwrite": True}]}
    blobs = {"d0": gst.create_blob(gb.seal(data, aad("emu", kind, uid, "d0"))),
             "m": gst.create_blob(gb.seal(json.dumps(man).encode(), aad("emu", kind, uid, "m")))}
    t = time.time()
    gst.create_branch("relay/emu/up/%s/%s" % (g["gid"], uid), gst.create_orphan_commit_of_blobs(blobs, "up"))
    cid = wait(lambda: gst.ref_sha("relay/emu/res/" + uid), 120, 1)
    gdt = time.time() - t
    check(bool(cid), "직원 도구 업로드에 TV 가 답함 (도구 상자, %.1f초)" % gdt)
    check(gdt < 15, "직원 도구도 종으로 바로 깸 — 15초 안 (%.1f초)" % gdt)
    if cid:
        res = json.loads(gb.open(gst.blob(gst.commit_files(cid)["m"]), aad("emu", "res", uid, "m")))
        check(bool(res.get("ok")), "직원 도구 업로드 성공")
        gst.delete_branch("relay/emu/res/" + uid)
    check(tv_sha("emu/tool.json") == hashlib.sha256(data).hexdigest(), "TV 의 직원 도구 파일 일치")

    # 5) 남은 것: 상태 하나뿐
    time.sleep(3)
    refs = admin_list(box, "r")
    commits, objs = admin_list(box, "c"), admin_list(box, "o")
    say("  관리자 상자: 이름표 %s · 묶음 %d · 조각 %d" % (refs, len(commits), len(objs)))
    check(refs == ["relay~emu~state"], "작업·결과 이름표가 모두 지워짐 (상태만 남음)")
    check(len(commits) == 1 and len(objs) == 1, "작업·결과 조각이 모두 지워짐 (상태 묶음 1 · 조각 1)")
    grefs, gobjs = admin_list(gbox, "r"), admin_list(gbox, "o")
    check(not grefs and not gobjs, "직원 도구 상자가 비었음 (%d · %d)" % (len(grefs), len(gobjs)))

    # 6) 보안 규칙
    def code_of(url: str, method: str = "GET", headers: dict | None = None, body: bytes | None = None) -> int:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body, method=method, headers=headers or {}), timeout=20) as x:
                return x.status
        except urllib.error.HTTPError as e:
            return e.code
    fsdoc = "%s/v1/projects/%s/databases/(default)/documents/b/%s/r/relay~emu~state" % (HOST_EP["fs"], PROJECT, box)
    check(code_of(fsdoc) in (401, 403), "규칙: 로그인 없이 Firestore 읽기 거절")
    tok = gst.auth.token()
    short = "%s/v1/projects/%s/databases/(default)/documents/b/short/r/x" % (HOST_EP["fs"], PROJECT)
    check(code_of(short, headers={"Authorization": "Bearer " + tok}) == 403, "규칙: 43자가 아닌 상자 거절")
    check(code_of("%s/b/%s/v.json?ns=%s" % (HOST_EP["db"], box, NS)) in (401, 403), "규칙: 로그인 없이 Realtime DB 읽기 거절")
    check(code_of("%s/b.json?ns=%s&auth=%s" % (HOST_EP["db"], NS, tok)) in (401, 403), "규칙: 상자 목록 읽기 거절")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        traceback.print_exc()
        fails.append("예외: %r" % e)
    sh(f"adb logcat -d -s RelayWorker FireBell FireStore Pairing > {OUT}/relay-logcat.txt", check_rc=False)
    (OUT / "report.txt").write_text("\n".join(report + ["", "실패: %d" % len(fails)] + fails), encoding="utf-8")
    print("실패:", fails if fails else "없음")
    sys.exit(1 if fails else 0)

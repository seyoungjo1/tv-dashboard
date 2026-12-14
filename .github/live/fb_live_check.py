#!/usr/bin/env python3
"""진짜 Firebase 프로젝트(tv-dash-8fe20) 점검 — 콘솔 설정(익명 로그인 · Firestore 규칙 · Realtime DB 규칙)이 맞는지.
임시 키로 만든 빈 상자에 조각 3개(2.5MB) → 묶음 → 이름표 → 종 → 읽기 → 지우기, 그리고 규칙이 막아야 할 것을 막는지.
남기는 것: 익명 계정 하나(다음 실행부터 다시 씀 — 이 러너는 매번 새것이라 하나씩 생김)."""
import os, sys, time, json, urllib.request, urllib.error
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "pc"))
os.environ["TVRELAY_FIREBASE"] = "1"
from tvrelay import firebase, crypto

fails = []
def check(ok, what):
    print(("  ✔ " if ok else "  ✘ ") + what, flush=True)
    if not ok: fails.append(what)

def code(url, **h):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=30) as r: return r.status
    except urllib.error.HTTPError as e: return e.code

f = firebase.Fire(crypto.new_key(), auth_store=None)
try:
    tok = f.auth.token()
    check(bool(tok), "익명 로그인 (Authentication → 익명 사용 설정)")
except Exception as e:
    check(False, "익명 로그인 실패: %s" % e); sys.exit(1)
try:
    t = time.time()
    big = os.urandom(2_500_000)
    oids = {}
    C = 960 * 1024
    for i in range(0, len(big), C):
        oids["d%d" % (i // C)] = f.create_blob(big[i:i + C])
    oids["m"] = f.create_blob(b"m")
    cid = f.create_orphan_commit_of_blobs(oids, "live-check")
    f.create_branch("relay/live-check/job/1-a", cid)
    check(True, "Firestore 쓰기 (조각 %d개 · 묶음 · 이름표) + Realtime DB 종 — %.1f초" % (len(oids), time.time() - t))
    time.sleep(1.6)
    t = time.time()
    got = f.matching("relay/live-check/job/")
    fl = f.commit_files(cid)
    same = b"".join(f.blob(fl["d%d" % i]) for i in range(3)) == big
    check(got == [("relay/live-check/job/1-a", cid)] and same, "읽기 (목록 · 조각 내용 일치) — %.1f초" % (time.time() - t))
    f.delete_branch("relay/live-check/job/1-a")
    time.sleep(1.6)
    check(f.matching("relay/live-check/job/") == [] and f.ref_sha_fresh("relay/live-check/job/1-a") is None, "지우기 (이름표 · 묶음 · 조각)")
    pid = os.urandom(8).hex()
    f.pair_put(pid, b"x"); ok = f.pair_exists(pid); f.pair_delete(pid)
    check(ok and not f.pair_exists(pid), "연결 코드 문서 p/<id> 쓰기 · 읽기 · 지우기")
except Exception as e:
    check(False, "Firebase 사용 실패: %s" % e)
fs = "%s/v1/projects/%s/databases/(default)/documents" % (f.ep["fs"], f.ep["project"])
DB = f.ep["db"]
NS = ("&ns=" + f.ep["ns"]) if f.ep["ns"] else ""
check(code(fs + "/b/%s/r/x" % f.box) in (401, 403), "규칙: 로그인 없이 Firestore 거절")
check(code(fs + "/b/short/r/x", Authorization="Bearer " + tok) == 403, "규칙: 43자가 아닌 상자 거절")
check(code(fs + "/p", Authorization="Bearer " + tok) == 403, "규칙: 연결 문서 목록 거절")
check(code(fs + "/zzz/x", Authorization="Bearer " + tok) == 403, "규칙: 다른 경로 거절")
check(code("%s/b/%s/v.json?x=1%s" % (DB, f.box, NS)) in (401, 403), "규칙: 로그인 없이 Realtime DB 거절")
check(code("%s/b.json?auth=%s%s" % (DB, tok, NS)) in (401, 403), "규칙: Realtime DB 상자 목록 거절")
check(code("%s/b/%s/v.json?auth=%s%s" % (DB, f.box, tok, NS)) == 200, "Realtime DB: 내 상자 읽기")
print("실패:", fails or "없음")
sys.exit(1 if fails else 0)

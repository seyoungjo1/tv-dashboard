import os

# 예전 시험들은 가짜 GitHub 만 쓴다 — Firebase 시험(test_firebase.py)은 가짜 Firebase 주소를 직접 넣는다
os.environ.setdefault("TVRELAY_FIREBASE", "0")

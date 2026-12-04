"""dpsphoto — 회사 SSO 로 로그인해 DPS 제품 사진 주소를 CSV 로 저장한다 (dswcal 과 같은 방식)."""
from pathlib import Path

__version__ = (Path(__file__).resolve().parent / "VERSION").read_text(encoding="utf-8").strip()

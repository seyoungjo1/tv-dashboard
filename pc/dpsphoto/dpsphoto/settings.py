"""설정 — settings.json (비밀 없음): 저장 경로 · SKU 앞자리 거르기.

    settings.json
    { "output_path": "C:\\\\dps" }     ← 폴더면 그 안에 dps_photos.csv, 파일 이름(.csv)까지 적으면 그 파일로. 비우면 프로그램 폴더
    { "sku_prefix": "1" }             ← 이 앞자리로 시작하는 SKU 만 저장 (쉼표로 여러 개: "1,2"). 기본 "1", 빈칸이면 전부

화면(dps_photos.bat)에서 바꾸고, dps_photos.bat /q (작업 스케줄러) 도 같은 경로에 저장한다.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SETTINGS_NAME = "settings.json"
CSV_NAME = "dps_photos.csv"


def load(root: Path) -> dict[str, Any]:
    try:
        d = json.loads((Path(root) / SETTINGS_NAME).read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save(root: Path, **changes: Any) -> dict[str, Any]:
    cfg = load(root)
    cfg.update(changes)
    p = Path(root) / SETTINGS_NAME
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return cfg


DEFAULT_SKU_PREFIX = "1"


def sku_prefix(cfg: dict[str, Any]) -> str:
    v = cfg.get("sku_prefix")
    return DEFAULT_SKU_PREFIX if v is None else str(v)


def clean_prefix(v: str) -> str:
    """'1, 2' → '1,2'. 글자·숫자만."""
    parts = [p.strip() for p in str(v or "").split(",")]
    for p in parts:
        if p and not p.isalnum():
            raise ValueError("SKU 앞자리에는 글자·숫자와 쉼표만 쓸 수 있습니다")
    return ",".join(p for p in parts if p)


def output_path(root: Path, value: str = "") -> Path:
    """폴더 → 그 안의 dps_photos.csv · .csv 파일 → 그 파일 · 비우면 프로그램 폴더. 상대 경로는 프로그램 폴더 기준."""
    v = (value or "").strip().strip('"')
    if not v:
        return Path(root) / CSV_NAME
    p = Path(v)
    if not p.is_absolute():
        p = Path(root) / p
    if p.suffix.lower() != ".csv":
        p = p / CSV_NAME
    return p

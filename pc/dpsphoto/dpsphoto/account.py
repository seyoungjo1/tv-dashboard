"""회사 계정 보관 — account.json (비밀번호는 Windows DPAPI 암호화). dswcal/account.py (그 원본 s4bridge/account.py) 와 같은 규칙.

    account.json
    {
      "user_id": "DS250105",          ← SSO 홈페이지(dsin) 로그인 아이디
      "password_dpapi": "<base64>",   ← 이 PC 의 이 Windows 계정에서만 풀리는 암호문
      "saved_at": "2026-10-08T09:00:00"
    }

· 비밀번호는 DPAPI(CryptProtectData)로만 저장한다. DPAPI 가 없는 환경(윈도우가 아님)에서는 **저장하지 않는다**.
  평문 저장 선택지는 두지 않는다.
· 이 파일은 .gitignore 에 있다. 비밀번호 원문은 로그·화면 어디에도 들어가지 않는다.
"""
from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

ACCOUNT_NAME = "account.json"


class AccountError(Exception):
    pass


# ── DPAPI ──
def dpapi_available() -> bool:
    try:
        import win32crypt  # type: ignore  # noqa: F401
    except Exception:
        return False
    return True


def dpapi_encrypt(text: str) -> str:
    import win32crypt  # type: ignore

    blob = win32crypt.CryptProtectData(text.encode("utf-8"), "dpsphoto", None, None, None, 0)
    return base64.b64encode(blob).decode("ascii")


def dpapi_decrypt(token: str) -> str:
    import win32crypt  # type: ignore

    raw = base64.b64decode(token.encode("ascii"))
    out = win32crypt.CryptUnprotectData(raw, None, None, None, 0)
    data = out[1] if isinstance(out, tuple) else out
    return bytes(data).decode("utf-8")


# ── 계정 ──
@dataclass
class Account:
    user_id: str = ""
    password: str = ""
    saved_at: str = ""
    stored_as: str = ""          # "dpapi" | ""
    warnings: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return bool(self.user_id and self.password)

    def describe(self) -> dict[str, Any]:
        """화면에 보여 줘도 되는 것만 — 비밀번호는 있는지 없는지만."""
        return {"user_id": self.user_id, "has_password": bool(self.password), "saved_at": self.saved_at,
                "stored_as": self.stored_as, "warnings": list(self.warnings), "dpapi": dpapi_available()}


def account_path(root: Path) -> Path:
    return Path(root) / ACCOUNT_NAME


def load(root: Path) -> Account:
    """저장된 계정. 없거나 못 풀면 빈 값 (+warnings). 예외는 내지 않는다."""
    p = account_path(root)
    a = Account()
    if not p.is_file():
        return a
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as e:
        a.warnings.append("%s 를 읽지 못했습니다: %s" % (p.name, e))
        return a
    if not isinstance(d, dict):
        a.warnings.append("%s 의 모양이 다릅니다 (JSON 객체가 아님)" % p.name)
        return a
    a.user_id = str(d.get("user_id") or "")
    a.saved_at = str(d.get("saved_at") or "")
    tok = d.get("password_dpapi")
    if tok:
        try:
            a.password = dpapi_decrypt(str(tok))
            a.stored_as = "dpapi"
        except Exception as e:
            a.warnings.append("저장된 비밀번호를 풀지 못했습니다 (%s) — 다른 PC/계정에서 만든 파일이거나 Windows 비밀번호가 바뀐 경우. "
                              "계정을 다시 저장하세요." % e.__class__.__name__)
    return a


def save(root: Path, user_id: str, password: str) -> dict[str, Any]:
    """계정을 저장한다. 비밀번호는 DPAPI 로만 — 없으면 AccountError (평문 저장 안 함)."""
    user_id = (user_id or "").strip()
    if not user_id:
        raise AccountError("아이디가 비어 있습니다")
    if not (password or "").strip():
        raise AccountError("비밀번호가 비어 있습니다")
    if not dpapi_available():
        raise AccountError("이 환경에서는 비밀번호를 암호화(Windows DPAPI)할 수 없어 저장하지 않습니다 — Windows 에서 저장하세요")
    p = account_path(root)
    doc = {"user_id": user_id, "password_dpapi": dpapi_encrypt(password),
           "saved_at": datetime.now().isoformat(timespec="seconds")}
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _restrict(tmp)
    tmp.replace(p)
    return {"path": str(p), "how": "dpapi", "user_id": user_id}


def clear(root: Path) -> bool:
    p = account_path(root)
    if p.is_file():
        p.unlink()
        return True
    return False


def _restrict(p: Path) -> None:
    try:
        if os.name != "nt":
            p.chmod(0o600)
    except OSError:
        pass

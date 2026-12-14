"""사진은 TV 로 보내기 전에 1MB 이하로 줄인다 (1.12.0~).

  · 대상: .jpg .jpeg .png .webp 이면서 1MB(LIMIT) 를 넘는 것. 1MB 이하는 손대지 않는다.
  · 긴 변을 1920px(TV 화면)로 줄이고, 그래도 크면 JPEG·WebP 는 화질을 90 → 50 으로, PNG 는 색 수를 줄이고,
    그래도 크면 크기를 85% 씩 더 줄인다. 이름·형식(확장자)은 그대로 — TV 의 화면(HTML)이 같은 이름으로 쓴다.
  · 같은 사진이면 언제나 같은 결과가 나온다 → '바뀐 파일만 보내기' 가 줄인 결과로 비교해 매번 다시 보내지 않는다.
  · 원본은 PC 에 그대로 둔다. Pillow 가 없으면 줄이지 않고 그대로 보낸다 (경고만).
"""
from __future__ import annotations

import io
from typing import Callable

LIMIT = 1_000_000
MAX_PX = 1920
EXTS = ("jpg", "jpeg", "png", "webp")


def is_photo(name: str) -> bool:
    return name.rsplit(".", 1)[-1].lower() in EXTS if "." in name else False


def _fmt(n: int) -> str:
    return "%.1f MB" % (n / 1048576) if n >= 1048576 else "%d KB" % (n // 1024)


def shrink(name: str, data: bytes, limit: int = LIMIT) -> bytes:
    """limit 이하로 줄인 내용 (못 줄이면 원본)"""
    if len(data) <= limit or not is_photo(name):
        return data
    from PIL import Image, ImageOps  # type: ignore
    ext = name.rsplit(".", 1)[-1].lower()
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)                 # 휴대폰 사진의 회전 정보를 실제 회전으로 (EXIF 를 버려도 바로 서게)
    alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    w, h = im.size
    scale = min(1.0, MAX_PX / max(w, h))
    best = data
    for _ in range(12):
        size = (max(1, int(w * scale)), max(1, int(h * scale)))
        cur = im.resize(size, Image.LANCZOS) if size != (w, h) else im
        tries: list[bytes] = []
        if ext in ("jpg", "jpeg"):
            rgb = cur.convert("RGB")
            for q in (90, 85, 80, 75, 70, 60, 50):
                b = io.BytesIO(); rgb.save(b, "JPEG", quality=q, optimize=True, progressive=True); tries.append(b.getvalue())
                if len(tries[-1]) <= limit:
                    break
        elif ext == "webp":
            src = cur.convert("RGBA" if alpha else "RGB")
            for q in (90, 80, 70, 60, 50):
                b = io.BytesIO(); src.save(b, "WEBP", quality=q, method=4); tries.append(b.getvalue())
                if len(tries[-1]) <= limit:
                    break
        else:                                         # png: 그대로 → 256색
            src = cur.convert("RGBA" if alpha else "RGB")
            b = io.BytesIO(); src.save(b, "PNG", optimize=True); tries.append(b.getvalue())
            if len(tries[-1]) > limit:
                q = src.quantize(colors=256, method=Image.Quantize.FASTOCTREE if alpha else Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
                b = io.BytesIO(); q.save(b, "PNG", optimize=True); tries.append(b.getvalue())
        small = min(tries, key=len)
        if len(small) < len(best):
            best = small
        if len(best) <= limit:
            return best
        scale *= 0.85
    return best


def prepare(name: str, data: bytes, echo: Callable[[str], None] = print) -> bytes:
    """보내기 직전에 부른다. 줄였으면 화면에 알리고 줄인 내용을, 아니면 원본을 돌려준다"""
    if len(data) <= LIMIT or not is_photo(name):
        return data
    try:
        out = shrink(name, data)
    except ImportError:
        echo("  ! %s: 사진 줄이기 도구(Pillow)가 없어 %s 그대로 보냅니다 — tvrun.bat 을 다시 실행하면 설치됩니다" % (name, _fmt(len(data))))
        return data
    except Exception as e:                            # 깨진 그림 등 — 그대로 보낸다 (TV 에서도 못 열 수 있음)
        echo("  ! %s: 사진을 줄이지 못해 그대로 보냅니다 (%s)" % (name, e))
        return data
    if out is not data:
        echo("  사진 줄임: %s %s → %s" % (name, _fmt(len(data)), _fmt(len(out))))
    return out

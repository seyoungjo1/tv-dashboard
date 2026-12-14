"""사진 1MB 이하 줄이기"""
from __future__ import annotations

import io
import os
import unittest

from tvrelay import photo

try:
    from PIL import Image
except ImportError:          # pragma: no cover
    Image = None


def noise(w: int, h: int, mode: str = "RGB") -> "Image.Image":
    return Image.frombytes(mode, (w, h), os.urandom(w * h * len(mode)))


@unittest.skipIf(Image is None, "Pillow 없음")
class PhotoTest(unittest.TestCase):
    def enc(self, im, fmt: str, **kw) -> bytes:
        b = io.BytesIO(); im.save(b, fmt, **kw); return b.getvalue()

    def test_big_jpeg_goes_under_1mb_and_is_still_jpeg(self) -> None:
        raw = self.enc(noise(4000, 3000), "JPEG", quality=95)
        self.assertGreater(len(raw), 5_000_000)
        out = photo.prepare("main/사진.jpg", raw, echo=lambda *_: None)
        self.assertLessEqual(len(out), photo.LIMIT)
        im = Image.open(io.BytesIO(out))
        self.assertEqual(im.format, "JPEG")
        self.assertLessEqual(max(im.size), 1920)

    def test_png_with_transparency_keeps_alpha(self) -> None:
        raw = self.enc(noise(2500, 2500, "RGBA"), "PNG")
        out = photo.prepare("a/b.png", raw, echo=lambda *_: None)
        self.assertLessEqual(len(out), photo.LIMIT)
        im = Image.open(io.BytesIO(out))
        self.assertEqual(im.format, "PNG")
        self.assertIn("A", im.convert("RGBA").getbands())
        self.assertTrue(im.mode in ("RGBA", "P"))

    def test_same_input_gives_same_output(self) -> None:
        raw = self.enc(noise(3000, 2000), "JPEG", quality=95)
        self.assertEqual(photo.shrink("x.jpg", raw), photo.shrink("x.jpg", raw))

    def test_small_photo_and_other_files_untouched(self) -> None:
        small = self.enc(noise(300, 300), "JPEG")
        self.assertIs(photo.prepare("x.jpg", small, echo=lambda *_: None), small)
        big = os.urandom(2_000_000)
        self.assertIs(photo.prepare("x.json", big, echo=lambda *_: None), big)

    def test_broken_image_is_sent_as_is(self) -> None:
        bad = b"\xff\xd8" + os.urandom(1_200_000)
        msgs = []
        self.assertIs(photo.prepare("x.jpg", bad, echo=msgs.append), bad)
        self.assertTrue(msgs)


if __name__ == "__main__":
    unittest.main()

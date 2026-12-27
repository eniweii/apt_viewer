"""Tests for the resolution scale of FNG/fng_render.py and the size table of FNG/fng_player.py (no game files).
Run: python tests/test_fng_render.py   (the player part needs tkinter and is skipped without it)"""
import os
import struct
import sys
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for sub in ("FNG", "common"):
    sys.path.insert(0, os.path.join(ROOT, sub))
import fng_font  # noqa: E402
import fng_render as R  # noqa: E402
import fng_tpk  # noqa: E402
from PIL import Image  # noqa: E402


def obj(guid, pos, size, kind=R.TYPE_SIMPLE, parent=None, color=(255, 255, 255, 255)):
    return SimpleNamespace(guid=guid, parent=parent, type=kind, flags=0, scripts=[], resource=None, text={}, name="o%d" % guid,
                           name_hash=guid, props={"Position": pos, "Size": size, "Color": color})


def scene(*objects):
    return R.Scene(SimpleNamespace(objects=list(objects), name="T"))


def area(img):
    return sum(img.getchannel("R").histogram()[201:])


class Scale(unittest.TestCase):
    def test_default_scale_is_height_over_480(self):
        sc = scene(obj(1, (0, 0, 0), (200, 100, 1)))
        sc.render(640, 480)
        self.assertEqual(sc._scale, 1.0)
        sc.render(1280, 720)
        self.assertEqual(sc._scale, 1.5)
        sc.render(1920, 1080)
        self.assertEqual(sc._scale, 2.25)

    def test_polygon_scales_about_the_center(self):
        sc = scene(obj(1, (50, -20, 0), (200, 100, 1)))
        sc.render(640, 480)
        base = sc.polygon_of(next(iter(sc.nodes.values())))
        for w, h in ((960, 720), (1440, 1080), (1920, 1440)):
            sc.render(w, h)
            poly = sc.polygon_of(next(iter(sc.nodes.values())))
            k = h / 480
            for (bx, by), (x, y) in zip(base, poly):
                self.assertAlmostEqual((bx - 320) * k + w / 2, x, places=6)
                self.assertAlmostEqual((by - 240) * k + h / 2, y, places=6)

    def test_16_9_sizes_are_standard(self):
        sc = scene(obj(1, (0, 0, 0), (100, 100, 1)))
        for w, h in ((854, 480), (1280, 720), (1920, 1080), (2560, 1440)):
            img = sc.render(w, h)
            self.assertEqual(img.size, (w, h))

    def test_picture_is_not_reused_between_resolutions(self):
        sc = scene(obj(1, (0, 0, 0), (200, 100, 1)))
        a1 = area(sc.render(640, 480))
        a2 = area(sc.render(960, 720))
        a3 = area(sc.render(640, 480))
        self.assertAlmostEqual(a2 / a1, 2.25, delta=0.05)
        self.assertEqual(a1, a3)

    def test_hit_testing_follows_the_logical_position(self):
        sc = scene(obj(1, (100, 0, 0), (60, 60, 1)))
        for w, h in ((640, 480), (1280, 720), (1920, 1080)):
            sc.render(w, h)
            k = h / 480
            x, y = w / 2 + 100 * k, h / 2
            self.assertEqual(len(sc.objects_at(x, y)), 1)
            self.assertEqual(sc.objects_at(w / 2 - 100 * k, y), [])

    def test_fallback_bounds_scale(self):
        group = obj(1, (40, 30, 0), (1, 1, 1), kind=R.TYPE_GROUP)
        sc = scene(group)
        sc.render(1280, 720)
        x0, y0, x1, y1 = sc.node_bounds(sc.nodes[1])
        self.assertAlmostEqual(x0, 640 + 40 * 1.5)
        self.assertAlmostEqual(y0, 360 + 30 * 1.5)


class PlayerSizes(unittest.TestCase):
    def test_table(self):
        try:
            import fng_player as P
        except Exception as e:                     # no tkinter / display
            self.skipTest(str(e))
        for aspect, ratio in (("4:3", 4 / 3), ("16:9", 16 / 9)):
            for res in P.RESOLUTIONS:
                w, h = P.OUTPUT_SIZES[(aspect, res)]
                self.assertEqual(h, int(res[:-1]))
                self.assertLessEqual(abs(w / h - ratio), 0.002)
        self.assertEqual(P.OUTPUT_SIZES[("16:9", "720p")], (1280, 720))
        self.assertEqual(P.OUTPUT_SIZES[("16:9", "1080p")], (1920, 1080))


class GameLines(unittest.TestCase):
    def test_undercover_is_laid_out_for_720_lines(self):
        class Undercover(R.Resolver):
            def lines(self):
                return R.LOGICAL_HEIGHT_UNDERCOVER
        s = scene(obj(1, (0, 0, 0), (100, 100, 1)))
        big = area(s.render(1280, 720))
        s.resolver = Undercover()
        s._frame_key = None
        self.assertAlmostEqual(big / area(s.render(1280, 720)), 2.25, delta=0.06)


def font_block(glyphs, kerning, ascent=20):
    """A font block: glyphs = [(code, height, y offset)], kerning = [(first, second, value)] or None for no table."""
    head = bytearray(0x90)
    head[:4] = b"FntF"
    end = 0x90 + 16 * len(glyphs)
    struct.pack_into("<HHBBBB", head, 0x0A, len(glyphs) + 1, 5, 0, 0, 0, 0)
    head[0x12], head[0x13] = ascent, 5
    struct.pack_into("<II", head, 0x18, 0 if kerning is None else end, 0)
    struct.pack_into("<I", head, 0x24, ascent + 5)
    data = bytearray(0x200)
    data[4:8] = b"FONT"
    data += head
    for code, height, y in glyphs:
        data += struct.pack("<HBBHH4bHh", code, 8, height, 1, 1, 0, 0, y, 0, 0, 9)
    if kerning is not None:
        data += struct.pack("<I3x", len(kerning))
        for first, second, value in kerning:
            data += struct.pack("<BBBb", first, second, 0, value)
    return bytes(data) + bytes(32)


class Fonts(unittest.TestCase):
    def test_a_font_without_a_kerning_table(self):
        font = fng_font.parse_font(font_block([(65, 15, 0), (66, 15, 2)], None))
        self.assertEqual(sorted(font.glyphs), [65, 66])
        self.assertEqual(font.kerning, {})
        self.assertEqual(font.warnings, [])

    def test_offsets_from_the_line_top_stay(self):
        font = fng_font.parse_font(font_block([(65, 15, -1), (66, 15, 2)], []))
        self.assertEqual([font.glyphs[c].y_offset for c in (65, 66)], [-1, 2])

    def test_offsets_from_the_baseline_are_moved_to_the_line_top(self):
        font = fng_font.parse_font(font_block([(65, 20, -19), (46, 3, -2)], None))
        self.assertEqual([font.glyphs[c].y_offset for c in (65, 46)], [1, 18])


class OutsideTheTexture(unittest.TestCase):
    """The header of a texture says whether it repeats or holds its edge."""
    def setUp(self):
        self.img = Image.new("RGBA", (2, 1))
        self.img.putdata([(10, 0, 0, 255), (20, 0, 0, 255)])

    def reds(self, repeat):
        if repeat is not None:
            self.img.info["repeat"] = repeat
        out, _uv = R.tile_mask(self.img, [(-1, 0), (3, 0), (3, 0.5), (-1, 0.5)])
        return [out.getpixel((x, 0))[0] for x in range(out.width)]

    def test_repeats(self):
        for repeat in (None, 1, 3):
            self.assertEqual(self.reds(repeat), [10, 20] * 3)

    def test_holds_the_edge(self):
        for repeat in (0, 2):
            self.assertEqual(self.reds(repeat), [10, 10, 10, 20, 20, 20])

    def test_each_direction_on_its_own(self):
        img = Image.new("RGBA", (1, 2))
        img.putdata([(1, 0, 0, 255), (2, 0, 0, 255)])
        img.info["repeat"] = 1
        out, uv0, uv1 = R.tile_image(img, (0.0, -1.0), (1.0, 2.0))
        self.assertEqual([out.getpixel((0, y))[0] for y in range(6)], [1, 1, 1, 2, 2, 2])
        self.assertEqual((uv0, uv1), ((0.0, 0.0), (1.0, 1.0)))

    def test_the_header_byte_reaches_the_picture(self):
        buf = bytearray(0x5A)
        struct.pack_into("<iiii", buf, 0x14, 0, 0, 4, 0)
        struct.pack_into("<HH", buf, 0x28, 1, 1)
        buf[0x2E], buf[0x33] = 32, 3
        tex = fng_tpk.TpkTexture()
        fng_tpk._header_fields(buf, 0, tex)
        tex.data = bytes(4)
        self.assertEqual(fng_tpk.decode(tex).info["repeat"], 3)


if __name__ == "__main__":
    unittest.main()

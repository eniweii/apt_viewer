#!/usr/bin/env python3
"""
apt_render.py

Draws one frame of an APT movie with Pillow (no Tk), and records what was drawn where, so a viewer can
answer "what is under this pixel". Used by apt_view.py.

What is drawn
  Shape       fill blocks as triangles; textured blocks sample the image with the block matrix
              (shape position -> image pixel); solid blocks use the block colour (RGBA).
  Text        APT font glyphs, scaled to the text height, aligned inside the text bounds.
              The text is the string in the movie (often a ~KEY localisation key) or {variable}.
  Sprite      its first frame, placed with the matrix and colour transform of the parent.
  clipDepth   objects above the mask object, up to the clip depth, are cut to the mask alpha.
  Missing     magenta (no pack has it), cyan (dynamic pack, not decoded), orange (no name entry), red (undecodable).
  Not drawn   buttons, morphs, static text, video, actions, timeline playback. Imported characters are marked.
Colour transform: scale and bias (both ARGB), out = in * scale + bias, composed down the tree the way Flash does (an object's own first, then its parents').
"""
import math

from PIL import Image, ImageChops, ImageDraw

import apt_font
import apt_movie as M

STATUS_COLORS = {"missing": (255, 0, 255, 150), "dynamic": (0, 220, 255, 150), "unnamed": (255, 160, 0, 150),
                 "undecodable": (255, 60, 60, 150)}


# ---- 2x3 matrices (a, b, c, d, tx, ty): x' = a x + c y + tx, y' = b x + d y + ty
def output_geometry(movie, scale=1.0, size=None):
    """(width, height, sx, sy) of a render, the same for both backends. Without size the canvas is the movie size
    times scale. With size (w, h) the canvas is exactly that and x and y are scaled on their own to fill it
    (stretch: no letterboxing, no cropping, so a preset with another aspect ratio distorts the movie)."""
    if size:
        w, h = max(1, int(size[0])), max(1, int(size[1]))
        return w, h, w / max(1, movie.width), h / max(1, movie.height)
    return max(1, int(movie.width * scale)), max(1, int(movie.height * scale)), scale, scale


def mmul(p, l):
    pa, pb, pc, pd, px, py = p
    la, lb, lc, ld, lx, ly = l
    return (pa * la + pc * lb, pb * la + pd * lb, pa * lc + pc * ld, pb * lc + pd * ld,
            pa * lx + pc * ly + px, pb * lx + pd * ly + py)


def minv(m):
    a, b, c, d, tx, ty = m
    det = a * d - b * c
    if abs(det) < 1e-9:
        return None
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return (ia, ib, ic, id_, -(ia * tx + ic * ty), -(ib * tx + id_ * ty))


def mapply(m, x, y):
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def argb(v):
    return ((v >> 16) & 255) / 255.0, ((v >> 8) & 255) / 255.0, (v & 255) / 255.0, ((v >> 24) & 255) / 255.0


# A colour transform down the tree: multipliers r g b a, then the additive offsets r g b a (0..1).
CX_IDENTITY = (1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0)
NO_ADD = (0.0, 0.0, 0.0, 0.0)


def cx_compose(cx, scale, bias):
    """The transform of an object inside its parents: its own scale and bias first, then the parents' (out = (in * s + b) * ps + pb)."""
    s, b = argb(scale), argb(bias)
    pa = cx_add(cx)
    return (cx[0] * s[0], cx[1] * s[1], cx[2] * s[2], cx[3] * s[3],
            b[0] * cx[0] + pa[0], b[1] * cx[1] + pa[1], b[2] * cx[2] + pa[2], b[3] * cx[3] + pa[3])


def cx_add(cx):
    """The additive part (a four-number multiplier-only tuple has none)."""
    return cx[4:8] if len(cx) >= 8 else NO_ADD


def mapped_extent(blk):
    """The triangles of a fill block mapped by its texture matrix: (x0, y0, x1, y1) in image pixels."""
    xs = [p[0] for tri in blk["triangles"] for p in tri]
    ys = [p[1] for tri in blk["triangles"] for p in tri]
    pts = [mapply(blk["matrix"], x, y) for x in (min(xs), max(xs)) for y in (min(ys), max(ys))]
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


def fit_matrix(blk, size):
    """Texture matrix of a block, scaled so the decoded image of size (w, h) fills what the matrix gives to a whole image.
    Only when the shape starts at the image corner (extent from 0,0); a sub part of an image keeps the file matrix.
    Use: the file matrix may expect another image size than the one decoded."""
    x0, y0, x1, y1 = mapped_extent(blk)
    w, h = x1 - x0, y1 - y0
    if min(abs(x0), abs(y0)) > 1.5 or w < 1 or h < 1:
        return blk["matrix"]
    rw, rh = size[0] / w, size[1] / h
    if abs(rw - 1) < 0.01 and abs(rh - 1) < 0.01:
        return blk["matrix"]
    a, b, c, d, tx, ty = blk["matrix"]
    return (a * rw, b * rh, c * rw, d * rh, tx * rw, ty * rh)


def shown_text(text):
    """A text as it is drawn: `~KEY` strings resolved. A `^` in front marks a text as raw (nfs.exe 0x5474E0 puts one there when it is missing; the
    scripts write "^" + name) and is not drawn; anywhere else it is the line break of the language files."""
    if text.startswith("^"):
        text = text[1:]
    elif LOCALIZE is not None:
        text = LOCALIZE(text)
    return text.replace("^", "\n").replace("\\n", "\n")


LOCALIZE = None        # callable(text) -> text that resolves `~KEY` strings; the viewer sets it from the engine's language tables (apt_view.py)


def text_measure(res):
    """Hook for Runtime.text_measure: textWidth of a text field, from the same glyph advances the renderer draws with. None: font not found."""
    def measure(movie, char, text):
        font_char = movie.chars.get(char["font_id"])
        font, _sheet = res.font_for(font_char["name"] if font_char else None, char["height"])
        if font is None:
            return None
        scale = char["height"] / font.nominal if char["height"] > 0 else 1.0
        return apt_font.text_width(font, text[text.startswith("^"):].replace("^", "\n").replace("\\n", "\n")) * scale
    return measure


class Renderer:
    bound_hash = None                     # TextureHash of the nearest clip above that has one
    bound_level = -9                      # how deep that clip is
    bound_direct = False                  # the object being drawn sits right in it

    def __init__(self, resources, boxes=False):
        self.res = resources
        self.boxes = boxes
        self.fit_textures = True        # stretch a texture to the decoded image size when the shape starts at its corner (see fit_matrix)
        self.loop_sprites = False       # False: a sprite stays on its last frame, True: it starts again
        self.grid = False               # 100 stage pixel grid
        self.anchors = False            # a cross at the origin of every sprite
        self.labels = False             # instance name or character id next to the anchor
        self.hits = []
        self.stats = {}
        self._text_cache = {}           # (font, text, align, width, wrap) -> glyph image, kept small

    # ---- layers (common/layer_panel.py): a layer is named by the depths it is placed at, from the stage down
    hidden, only, upto = frozenset(), None, None      # keys left out with all in them; the one key to draw; the number of the last thing drawn
    paper = None                                      # a picture under everything instead of the background (one layer shown alone)
    layer_rows = None                                 # a list: every object of the next picture is noted in it
    _key, _leaf, _mask = (), 0, False                 # where the drawing is, how many things it has drawn, whether it draws a mask

    def _begin(self, canvas=None):
        self.hits, self.stats = [], {}
        self._key, self._leaf, self._mask = (), 0, False
        if canvas is not None and self.paper is not None:
            canvas.paste(self.paper)

    def _is_hidden(self, key):
        return bool(self.hidden) and any(key[:i] in self.hidden for i in range(1, len(key) + 1))

    def _in_only(self, key):
        return self.only is None or key[:len(self.only)] == self.only or self.only[:len(key)] == key

    def _cuts(self, o):
        """False: this mask does not cut now, because it is left out or is the layer shown alone."""
        key = self._key + (o["depth"],)
        return not self._is_hidden(key) and not (self.only is not None and self.only[:len(key)] == key)

    def _layer(self, o, char, movie, cx, info, record):
        """Notes an object for the Layers list and says whether it is drawn. What is left out is still walked through, so the list stays whole."""
        key = info["key"] = self._key
        record = record and not self._mask                      # what is inside a mask is part of it: no number, and it goes on cutting
        group = char is not None and char["type"] == "Sprite"
        order = None
        if record and not group:
            self._leaf += 1
            order = self._leaf
        shown = not self._is_hidden(key) and (not record or self._in_only(key)) and (order is None or self.upto is None or order <= self.upto)
        if self.layer_rows is not None:
            detail = ""
            if char is None:
                detail = "not in this movie"
            elif char["type"] == "Text":
                mc = o.get("mc")
                text = mc.text_value() if mc is not None else None
                detail = (text if text is not None else char["text"] or char["variable"] or "").replace("\n", " ")[:60]
            elif char["type"] in ("Shape", "Bitmap"):
                ids = [char["id"]] if char["type"] == "Bitmap" else sorted({b["image"] for b in char.get("blocks") or () if b["image"]})
                detail = ", ".join((movie.png_name(i) or "image %d" % i).rsplit(".", 1)[0] for i in ids)
            self.layer_rows.append(dict(key=key, parent=key[:-1] or None, place=o["depth"], name=o["name"] or "#%d" % o["char"],
                                        kind=char["type"] if char is not None else "import", detail=detail, order=order, mask=not record,
                                        drawn=shown and cx[3] + cx_add(cx)[3] >= 0.5 / 255))
        return shown or group

    def layer_box(self, key):
        """Where a layer (all in it) was in the last picture, or None."""
        boxes = [b for b, info in self.hits if info.get("key", ())[:len(key)] == key]
        return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)) if boxes else None

    def layer_alone(self, key, draw, paper):
        """(picture, box) of one layer on `paper`: draw() draws the frame with this renderer. The state of the last picture stays."""
        kept = self.hits, self.stats, self.hidden, self.only, self.upto, self.layer_rows, self.paper, self.grid
        self.hidden, self.only, self.upto, self.layer_rows, self.paper, self.grid = frozenset(), key, None, None, paper, False
        try:
            img = draw()
            return img, self.layer_box(key)
        finally:
            self.hits, self.stats, self.hidden, self.only, self.upto, self.layer_rows, self.paper, self.grid = kept

    # ---- entry
    def render(self, movie, frame=0, scale=1.0, size=None):
        w, h, sx, sy = output_geometry(movie, scale, size)
        objs, bg, labels = movie.display_list(movie.frames, frame)
        r, g, b, a = argb(bg) if bg is not None else (0.2, 0.2, 0.2, 1.0)
        canvas = Image.new("RGBA", (w, h), (int(r * 255), int(g * 255), int(b * 255), 255))
        self._begin(canvas)
        self._list(canvas, movie, objs, (sx, 0, 0, sy, 0, 0), CX_IDENTITY, [], 0, frame)
        if self.grid:
            self._grid(canvas, sx, sy)
        return canvas, self.hits, labels

    def _grid(self, canvas, sx, sy):
        d = ImageDraw.Draw(canvas)
        for x in range(0, canvas.width, max(8, int(100 * sx))):
            d.line((x, 0, x, canvas.height), fill=(255, 255, 255, 40))
            d.text((x + 2, 2), str(int(x / sx)), fill=(255, 255, 255, 120))
        for y in range(0, canvas.height, max(8, int(100 * sy))):
            d.line((0, y, canvas.width, y), fill=(255, 255, 255, 40))
            d.text((2, y + 2), str(int(y / sy)), fill=(255, 255, 255, 120))

    def render_runtime(self, rt, scale=1.0, size=None):
        """Draw the current state of an apt_runtime.Runtime."""
        movie = rt.movie
        w, h, sx, sy = output_geometry(rt.stage, scale, size)
        r, g, b, _a = argb(rt.bg) if rt.bg is not None else (0.2, 0.2, 0.2, 1.0)
        canvas = Image.new("RGBA", (w, h), (int(r * 255), int(g * 255), int(b * 255), 255))
        self._begin(canvas)
        self._list(canvas, movie, rt.render_list(), (sx, 0, 0, sy, 0, 0), CX_IDENTITY, [], 0, rt.root.frame)
        if self.grid:
            self._grid(canvas, sx, sy)
        return canvas, self.hits

    # ---- display lists
    def _list(self, layer, movie, objs, m, cx, path, depth, clock):
        if depth > 12:
            return
        i = 0
        while i < len(objs):
            o = objs[i]
            clip = o["clip"]
            if clip not in (M.NO_CLIP, 0) and clip > o["depth"] and self._cuts(o):
                mask = Image.new("RGBA", layer.size, (0, 0, 0, 0))
                self._object(mask, movie, o, m, cx, path, depth, clock, record=False)
                j, inner = i + 1, []
                while j < len(objs) and objs[j]["depth"] <= clip:
                    inner.append(objs[j])
                    j += 1
                part = Image.new("RGBA", layer.size, (0, 0, 0, 0))
                self._list(part, movie, inner, m, cx, path, depth, clock)
                part.putalpha(ImageChops.multiply(part.getchannel("A"), mask.getchannel("A")))
                layer.alpha_composite(part)
                i = j
                continue
            self._object(layer, movie, o, m, cx, path, depth, clock)
            i += 1

    def _object(self, layer, movie, o, m, cx, path, depth, clock, record=True):
        """Draw one placed object. A clip the game gave a texture (`TextureHash`, see apt_runtime) lends it to the unnamed images below it."""
        mc = o.get("mc")
        th = mc.vars.get("TextureHash") if mc is not None else None
        prev, was = self.bound_hash, self.bound_level
        if isinstance(th, float) and th == th:
            self.bound_hash, self.bound_level = int(th), len(path)
        self.bound_direct = len(path) == self.bound_level + 1
        above, self._key = self._key, self._key + (o.get("depth", 0),)
        masked, self._mask = self._mask, self._mask or not record
        try:
            self._object_draw(layer, movie, o, m, cx, path, depth, clock, record)
        finally:
            self.bound_hash, self.bound_level = prev, was
            self._key, self._mask = above, masked

    def _bound_plain(self, char):
        """The runtime-bound texture for a shape that is only one filled rectangle: the other kind of placeholder (a black box right in the clip that
        carries the TextureHash, as in ChallengeSeries). (image, matrix image pixels -> shape) or None. ASSUMED: the picture fills the rectangle."""
        blocks = char.get("blocks") or []
        if not (self.bound_hash and self.bound_direct and len(blocks) == 1 and not blocks[0]["image"] and len(blocks[0]["triangles"]) == 2):
            return None
        im = self.res.image_for_hash(self.bound_hash)["image"]
        l, t, r, b = char["bounds"]
        return (im, ((r - l) / im.size[0], 0.0, 0.0, (b - t) / im.size[1], l, t)) if im is not None else None

    def _bound(self, im):
        """The runtime-bound texture instead of an unnamed image (a placeholder), when a clip above has one."""
        if im["status"] == "unnamed" and self.bound_hash is not None:
            return self.res.image_for_hash(self.bound_hash)
        return im

    def _object_draw(self, layer, movie, o, m, cx, path, depth, clock, record=True):
        mc = o.get("mc")                                    # a clip of the runtime: its own character (the root of a movie that loadMovie brought in has none in `movie`)
        if mc is not None:
            movie = mc.ctx.movie                            # an imported character belongs to its library movie
        char = mc.char if mc is not None and mc.char is not None else movie.chars.get(o["char"])
        mat = mmul(m, o["matrix"])
        ccx = cx_compose(cx, o["scale"], o.get("bias", 0))
        here = path + ["%s#%d" % (o["name"] or "obj", o["char"])]
        info = {"char": o["char"], "name": o["name"], "path": " > ".join(here), "movie": movie.name}
        if not self._layer(o, char, movie, ccx, info, record):
            return
        if char is None:
            imp = next((i for i in movie.imports if i["id"] == o["char"]), None)
            info.update(kind="import", detail="%s / %s" % (imp["movie"], imp["name"]) if imp else "character not in this movie")
            self._marker(layer, mat, info, record)
            return
        kind = char["type"]
        info["kind"] = kind
        info["mc"] = o.get("mc")
        if kind == "Shape":
            self._shape(layer, movie, char, mat, ccx, info, record)
        elif kind == "Text":
            self._text(layer, movie, char, mat, ccx, info, record, mc)
        elif kind == "Sprite":
            if self.anchors or self.labels:
                ax, ay = mapply(mat, 0, 0)
                d = ImageDraw.Draw(layer)
                if self.anchors:
                    d.line((ax - 5, ay, ax + 5, ay), fill=(0, 255, 255, 255))
                    d.line((ax, ay - 5, ax, ay + 5), fill=(0, 255, 255, 255))
                if self.labels:
                    d.text((ax + 6, ay + 2), o["name"] or "#%d" % o["char"], fill=(0, 255, 255, 255))
            if mc is not None:                              # runtime: the clip keeps its own frame and children
                self._list(layer, mc.ctx.movie, mc.render_list(), mat, ccx, here, depth + 1, mc.frame)
            else:
                n = len(char["frames"])
                sf = max(0, clock - o.get("born", 0))
                sf = (sf % n if self.loop_sprites else min(sf, n - 1)) if n else 0
                objs, _bg, _lb = movie.display_list(char["frames"], sf)
                self._list(layer, movie, objs, mat, ccx, here, depth + 1, sf)
        elif kind == "Bitmap":
            self._bitmap(layer, movie, char, mat, ccx, info, record)
        else:
            info["detail"] = "not drawn (%s)" % kind
            self._marker(layer, mat, info, record)

    # ---- leaves
    def _marker(self, layer, mat, info, record):
        x, y = mapply(mat, 0, 0)
        d = ImageDraw.Draw(layer)
        d.rectangle((x - 5, y - 5, x + 5, y + 5), outline=(255, 255, 0, 255))
        d.line((x - 5, y - 5, x + 5, y + 5), fill=(255, 255, 0, 255))
        if record:
            self.hits.append(((x - 6, y - 6, x + 6, y + 6), info))

    def _bitmap(self, layer, movie, char, mat, cx, info, record):
        """A bitmap character placed directly: the image at its own pixel size (a marker box if it has no pixels)."""
        im = self._bound(self.res.image(movie, char["id"]))
        self.stats[im["status"]] = self.stats.get(im["status"], 0) + 1
        info["images"] = [char["id"]]
        w, h = im["image"].size if im["image"] is not None else (32, 32)
        pts = [mapply(mat, x, y) for x, y in ((0, 0), (w, 0), (w, h), (0, h))]
        bx, by, rw, rh = self._region(layer, pts)
        if rw > 0 and rh > 0:
            if im["image"] is not None:
                region = self._sample(im["image"], mat, bx, by, rw, rh)
            else:
                region = Image.new("RGBA", (rw, rh), (0, 0, 0, 0))
                ImageDraw.Draw(region).polygon([(x - bx, y - by) for x, y in pts], fill=STATUS_COLORS.get(im["status"], (255, 0, 255, 150)))
            if region is not None:
                layer.alpha_composite(self._tint(region, cx[:4], cx_add(cx)), (bx, by))
        if self.boxes:
            ImageDraw.Draw(layer).polygon(pts, outline=(120, 255, 120, 255))
        if record:
            self.hits.append((self._bbox(pts), info))

    def _sample(self, img, mimg, bx, by, w, h):
        inv = minv(mimg)
        if inv is None:
            return None
        data = (inv[0], inv[2], inv[0] * bx + inv[2] * by + inv[4], inv[1], inv[3], inv[1] * bx + inv[3] * by + inv[5])
        return img.transform((w, h), Image.AFFINE, data, Image.BILINEAR)

    @staticmethod
    def _tint(region, rgba, add=NO_ADD):
        if min(rgba) >= 0.999 and not any(add):             # identity colour transform: nothing to do
            return region
        r, g, b, a = region.split()

        def f(ch, k, o):
            if o:                                           # out = in * k + o
                return ch.point(lambda v: min(255, max(0, int(v * k + o * 255.0))))
            return ch if k >= 0.999 else ch.point(lambda v: int(v * k))
        return Image.merge("RGBA", (f(r, rgba[0], add[0]), f(g, rgba[1], add[1]), f(b, rgba[2], add[2]), f(a, rgba[3], add[3])))

    def _region(self, layer, pts):
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        bx0, by0 = max(0, int(math.floor(min(xs)))), max(0, int(math.floor(min(ys))))
        bx1, by1 = min(layer.width, int(math.ceil(max(xs)))), min(layer.height, int(math.ceil(max(ys))))
        return bx0, by0, bx1 - bx0, by1 - by0

    def _shape(self, layer, movie, char, mat, cx, info, record):
        blocks = char.get("blocks")
        images = []
        if not blocks:                                  # geometry layout not understood: bounds only
            l, t, r, b = char["bounds"]
            pts = [mapply(mat, l, t), mapply(mat, r, t), mapply(mat, r, b), mapply(mat, l, b)]
            ImageDraw.Draw(layer).polygon(pts, outline=(120, 255, 120, 255))
            info["detail"] = "geometry not decoded, bounds only"
            if record:
                self.hits.append((self._bbox(pts), info))
            return
        allpts = []
        for blk in blocks:
            polys = [[mapply(mat, x, y) for x, y in tri] for tri in blk["triangles"]]
            pts = [p for poly in polys for p in poly]
            allpts += pts
            bx, by, w, h = self._region(layer, pts)
            if w <= 0 or h <= 0:
                continue
            mask = Image.new("L", (w, h), 0)
            dm = ImageDraw.Draw(mask)
            for poly in polys:
                dm.polygon([(x - bx, y - by) for x, y in poly], fill=255)
            c = blk["color"]
            tint = (((c >> 24) & 255) / 255.0, ((c >> 16) & 255) / 255.0, ((c >> 8) & 255) / 255.0, (c & 255) / 255.0)
            tint = tuple(tint[k] * cx[k] for k in range(4))
            region = None
            add = cx_add(cx)
            if blk["image"]:
                images.append(blk["image"])
                im = self._bound(self.res.image(movie, blk["image"]))
                self.stats[im["status"]] = self.stats.get(im["status"], 0) + 1
                if im["image"] is not None:
                    tinv = minv(fit_matrix(blk, im["image"].size) if self.fit_textures else blk["matrix"])
                    if tinv is not None:
                        region = self._sample(im["image"], mmul(mat, tinv), bx, by, w, h)
                if region is None:
                    col = STATUS_COLORS.get(im["status"], (255, 0, 255, 150))
                    region = Image.new("RGBA", (w, h), col)
                    tint, add = (1, 1, 1, cx[3]), NO_ADD
            else:
                plain = self._bound_plain(char)
                if plain is not None:
                    region, tint = self._sample(plain[0], mmul(mat, plain[1]), bx, by, w, h), cx[:4]
                else:
                    region = Image.new("RGBA", (w, h), (255, 255, 255, 255))
            region = self._tint(region, tint, add)
            region.putalpha(ImageChops.multiply(region.getchannel("A"), mask))
            layer.alpha_composite(region, (bx, by))
        info["images"] = images
        if self.boxes and allpts:
            ImageDraw.Draw(layer).rectangle(self._bbox(allpts), outline=(120, 255, 120, 255))
        if record and allpts:
            self.hits.append((self._bbox(allpts), info))

    @staticmethod
    def _bbox(pts):
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)

    def _text(self, layer, movie, char, mat, cx, info, record, mc=None):
        font_char = movie.chars.get(char["font_id"])
        font, sheet = self.res.font_for(font_char["name"] if font_char else None, char["height"])
        shown = mc.text_value() if mc is not None else None          # what the scripts put in the field, else the initial text
        text = shown if shown is not None else (char["text"] or ("{%s}" % char["variable"] if char["variable"] else ""))
        text = shown_text(text)
        l, t, r, b = char["bounds"]
        corners = [mapply(mat, l, t), mapply(mat, r, t), mapply(mat, r, b), mapply(mat, l, b)]
        info.update(text=text, variable=char["variable"], font=font_char["name"] if font_char else None, height=char["height"])
        if font is None or not text:
            info["detail"] = "font not found" if text else "empty text"
            if self.boxes or font is None:
                ImageDraw.Draw(layer).polygon(corners, outline=(255, 120, 120, 255))
            if record:
                self.hits.append((self._bbox(corners), info))
            return
        scale = char["height"] / font.nominal if char["height"] > 0 else 1.0
        align = char["align"] if char["align"] in (0, 1, 2) else 0
        bw, wrap = max(1, int((r - l - 4) / scale)), bool(char["wordwrap"] or char["multiline"])
        key = (id(font), text, align, bw, wrap)
        img = self._text_cache.get(key)
        if img is None:
            if len(self._text_cache) > 256:
                self._text_cache.clear()
            img = self._text_cache[key] = apt_font.render_text(font, sheet, text, align=align, box_width=bw, wrap=wrap)
        mimg = mmul(mat, (scale, 0, 0, scale, l + 2 - 2 * scale, t + 2 - 2 * scale))
        pts = [mapply(mimg, x, y) for x, y in ((0, 0), (img.width, 0), (img.width, img.height), (0, img.height))]
        bx, by, w, h = self._region(layer, pts)
        if w > 0 and h > 0:
            region = self._sample(img, mimg, bx, by, w, h)
            if region is not None:
                c = argb(char["color"])
                ca = cx_add(cx)                             # no alpha offset on text: the glyph box would show
                region = self._tint(region, (c[0] * cx[0], c[1] * cx[1], c[2] * cx[2], c[3] * cx[3]), (ca[0], ca[1], ca[2], 0.0))
                layer.alpha_composite(region, (bx, by))
        if self.boxes:
            ImageDraw.Draw(layer).polygon(corners, outline=(120, 255, 120, 255))
        if record:
            self.hits.append((self._bbox(corners), info))

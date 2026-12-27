#!/usr/bin/env python3
"""Checks for the Layers list: what the renderers note and leave out (both backends, a movie made here), the FNG scene, the list itself.
Run: python test_layers.py"""
import os
import sys
import types

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir)
sys.path[:0] = [os.path.join(ROOT, d) for d in ("Apt", "FNG", "common")]

from PIL import Image

import apt_movie as M
import apt_render
import fng_render
import layer_panel

ok = True


def check(name, cond):
    global ok
    print(("PASS " if cond else "FAIL ") + name)
    ok = ok and bool(cond)


# ---- a movie of three squares: red, a group with green in it, blue on top; and a mask over a white one
ONE = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def square(color, x, y, n=20):
    p = [(x, y), (x + n, y), (x + n, y + n), (x, y + n)]
    return dict(type="Shape", bounds=(x, y, x + n, y + n), blocks=[dict(triangles=[(p[0], p[1], p[2]), (p[0], p[2], p[3])], color=color, image=0, matrix=ONE)])


def placed(depth, char, name=None, clip=M.NO_CLIP):
    return dict(depth=depth, char=char, matrix=ONE, scale=0xFFFFFFFF, bias=0, name=name, clip=clip, born=0, events=[])


chars = {1: square(0xFF0000FF, 0, 0), 2: square(0x00FF00FF, 10, 0), 3: square(0x0000FFFF, 20, 0), 4: dict(type="Sprite", frames=[[]]),
         5: square(0xFFFFFFFF, 60, 0), 6: square(0x000000FF, 60, 0, 10), 7: dict(type="Sprite", frames=[[], []])}
stage = [placed(1, 1, "red"), placed(2, 4, "group"), placed(3, 3, "blue"), placed(4, 7, "mask", clip=6), placed(5, 5, "white")]
inside = {1: [placed(1, 2, "green")], 2: [placed(1, 6, "hole")]}
movie = types.SimpleNamespace(name="made", chars=chars, imports=[], frames=[[]], png_name=lambda i: None, width=100, height=40,
                              display_list=lambda frames, f: (stage, 0xFF202020, []) if len(frames) == 1 and frames is movie.frames else (inside[len(frames)], None, []))
apt_render.output_geometry = lambda mv, scale, size=None: (100, 40, 1.0, 1.0)
backends = [("pillow", apt_render.Renderer)]
try:
    import apt_render_skia
    backends.append(("skia", apt_render_skia.SkiaRenderer))
except ImportError:
    pass
try:
    import apt_render_skia_gpu
    apt_render_skia_gpu.SkiaGpuRenderer(None)
    backends.append(("skia-gpu", apt_render_skia_gpu.SkiaGpuRenderer))
except (ImportError, RuntimeError):
    pass
RED, GREEN, BLUE, WHITE, BACK = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255), (32, 32, 32)
for name, cls in backends:
    r = cls(None)
    at = lambda x, y=5: r.render(movie)[0].getpixel((x, y))[:3]
    r.layer_rows = []
    r.render(movie)
    rows, r.layer_rows = {x["key"]: x for x in r.layer_rows}, None
    check(name + ": every object is noted under its depths", set(rows) == {(1,), (2,), (2, 1), (3,), (4,), (4, 1), (5,)})
    check(name + ": things drawn are numbered from the back", [rows[k]["order"] for k in ((1,), (2,), (2, 1), (3,), (5,))] == [1, None, 2, 3, 4])
    check(name + ": a mask and what is in it have no number", rows[(4,)]["mask"] and rows[(4, 1)]["mask"] and rows[(4, 1)]["order"] is None)
    check(name + ": the whole picture", (at(5), at(15), at(25), at(65), at(75)) == (RED, GREEN, BLUE, WHITE, BACK))
    r.hidden = {(2,)}
    check(name + ": a group left out takes what is in it along", (at(15), at(25)) == (RED, BLUE))
    r.hidden = {(4,)}
    check(name + ": a mask left out does not cut", at(75) == WHITE)
    r.hidden, r.upto = frozenset(), 2
    check(name + ": drawn up to a number", (at(15), at(35), at(65)) == (GREEN, BACK, BACK))
    r.upto = 4
    check(name + ": the mask cuts whatever the number", at(75) == BACK)
    r.upto, r.only = None, (2, 1)
    check(name + ": only one", (at(5), at(15), at(35)) == (BACK, GREEN, BACK))
    r.only = None
    r.render(movie)
    hits = r.hits
    paper = Image.new("RGBA", (100, 40), (9, 9, 9, 255))
    img, box = r.layer_alone((3,), lambda: r.render(movie)[0], paper)
    check(name + ": one alone on its paper", img.getpixel((5, 5))[:3] == (9, 9, 9) and img.getpixel((25, 5))[:3] == BLUE and tuple(box) == (20, 0, 40, 20))
    check(name + ": and the last picture is still known", r.hits is hits and r.only is None and r.paper is None)
    check(name + ": the box of a group", tuple(r.layer_box((2,))) == (10, 0, 30, 20) and r.layer_box((9,)) is None)

# ---- the FNG scene
IMAGE, GROUP = fng_render.TYPE_IMAGE, fng_render.TYPE_GROUP


def thing(guid, kind, x, color, z=0, parent=None):
    return types.SimpleNamespace(guid=guid, type=kind, parent=parent, scripts=[], flags=0, name="o%d" % guid, resource=None, text={}, responses=[],
                                 props=dict(Position=(x, 0.0, z), Size=(20.0, 20.0, 1.0), Color=color) if kind != GROUP else {})


red, group = thing(1, IMAGE, -20, (255, 0, 0, 255), 5), thing(2, GROUP, 0, None)
green, blue = thing(3, IMAGE, 0, (0, 255, 0, 255), 3, group), thing(4, IMAGE, 20, (0, 0, 255, 255), 1)
scene = fng_render.Scene(types.SimpleNamespace(objects=[red, group, green, blue], name_of=str, hash_names={}))
look = lambda: [scene.render(100, 40, scale=1.0).getpixel((x, 20))[:3] for x in (30, 50, 70)]
check("fng: all of it", look() == [RED, GREEN, BLUE])
check("fng: numbered from the back", [scene.draw_order.get(scene.nodes[g]) for g in (1, 2, 3, 4)] == [1, None, 2, 3])
scene.upto = 2
check("fng: up to a number", look() == [RED, GREEN, (0, 0, 0)] and len(scene.draw_order) == 3)
scene.upto, scene.only = None, 2
check("fng: only a group", look() == [(0, 0, 0), GREEN, (0, 0, 0)])
scene.only = None
look()
drawn = list(scene._drawn)
img, box = scene.picture_of(scene.nodes[2], Image.new("RGBA", (100, 40), (9, 9, 9, 255)))
check("fng: one alone", img.getpixel((30, 20))[:3] == (9, 9, 9) and img.getpixel((50, 20))[:3] == GREEN and box == (40, 10, 60, 30) and scene._drawn == drawn)

# ---- the list
img = layer_panel.cropped(Image.new("RGB", (50, 50)), (10, 10, 20, 20))
check("list: cut to the layer", img.size == (23, 23) and layer_panel.cropped(Image.new("RGB", (50, 50)), (80, 80, 90, 90)) is None)
try:
    import tkinter as tk
    root = tk.Tk()
except Exception:                                           # no display here
    root = None
if root is not None:
    told, changed = [], []
    p = layer_panel.LayerPanel(root, lambda: changed.append((set(p.hidden), p.only, p.upto)), told.append, lambda key: Image.new("RGB", (30, 10)))
    p.pack()
    row = lambda key, order=None, parent=None, kind="Shape": dict(key=key, parent=parent, place=key[-1], name="n%s" % key[-1], kind=kind, detail="", order=order, drawn=True, mask=False)
    p.fill([row((1,), 1), row((2,), kind="Sprite"), row((2, 1), 2, (2,)), row((3,), 3)])
    top = p.tree.get_children()
    check("list: the topmost layer first", [p._keys[i] for i in top] == [(3,), (2,), (1,)] and [p._keys[i] for i in p.tree.get_children(top[1])] == [(2, 1)])
    p.tree.selection_set(p._ids[(2, 1)])
    root.update()
    check("list: a click is told", told == [(2, 1)] and p.selected == (2, 1))
    p.toggle((3,))
    p.scale.set(1)
    p.only_var.set(True)
    p._changed()
    check("list: what the picture has to leave out", changed[-1] == ({(3,)}, (2, 1), 1))
    p.fill([row((1,), 1), row((3,), 2)])
    check("list: another shape keeps what was chosen", p.hidden == {(3,)} and p.tree.set(p._ids[(3,)], "eye") == layer_panel.HIDDEN)
    p.show_all()
    check("list: all again", changed[-1] == (set(), None, None))
    p.reset()
    check("list: another screen", not p.tree.get_children() and p.selected is None)
    root.destroy()
sys.exit(0 if ok else 1)

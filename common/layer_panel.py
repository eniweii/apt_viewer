"""The Layers list of the apt viewer and the FNG player: what a picture is composed of, the topmost layer first.

After the "Objects" list of Ternary's Menus page: a tree of the objects with their kind and text, the ones not drawn in grey, linked with the picture
both ways. On top of that: the number a layer is drawn at, a dot to leave it out, "Only this one", a slider that draws the picture up to a layer, and
the selected layer alone on a checkerboard.

The host calls fill(rows) with the rows of the last picture (dicts, any order; `key` of a child starts with what its parent's says in `parent`):
  key, parent (None at the top), place (siblings are listed from the highest place down), name, kind, detail, order (number or None), drawn, mask
and gives  on_change()  the picture has to be drawn again (hidden, only, upto changed), on_select(key)  a row was clicked,
           picture(key) -> Pillow image of the layer alone, or None."""
import time
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

SHOWN, HIDDEN = "\u25cf", "\u25cb"           # a full and an empty dot
EVERY = 0.3                                 # seconds between two readings of a playing picture
PREVIEW = 150                               # height of the picture of one layer


def checkerboard(size, step=16):
    w, h = size
    img = Image.new("RGBA", (w, h), (92, 92, 96, 255))
    d = ImageDraw.Draw(img)
    for y in range(0, h, step):
        for x in range(step * (y // step % 2), w, 2 * step):
            d.rectangle((x, y, x + step - 1, y + step - 1), fill=(120, 120, 124, 255))
    return img


def cropped(img, box, pad=6):
    """The part of a picture inside box (x0, y0, x1, y1), a little larger; None when nothing is left of it."""
    x0, y0 = max(0, int(box[0]) - pad), max(0, int(box[1]) - pad)
    x1, y1 = min(img.width, int(box[2]) + pad + 1), min(img.height, int(box[3]) + pad + 1)
    return img.crop((x0, y0, x1, y1)) if x1 > x0 and y1 > y0 else None


class LayerPanel(ttk.Frame):
    def __init__(self, parent, on_change, on_select, picture):
        super().__init__(parent)
        self.on_change, self.on_select, self.picture = on_change, on_select, picture
        self.hidden, self.selected = set(), None
        self.rows, self._shape, self._keys, self._ids = {}, None, {}, {}
        self._last, self._quiet, self._photo = 0.0, False, None
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=2, pady=2)
        self.only_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="Only this one", variable=self.only_var, command=self._changed).pack(side="left")
        ttk.Button(bar, text="Show all", width=9, command=self.show_all).pack(side="left", padx=6)
        self.count = ttk.Label(bar, foreground="#777")
        self.count.pack(side="right")
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=2)
        ttk.Label(bar, text="Draw up to").pack(side="left")
        self.upto_var = tk.IntVar(value=0)
        self.scale = ttk.Scale(bar, from_=0, to=0, command=self._slid)
        self.scale.pack(side="left", fill="x", expand=True, padx=4)
        self.upto_text = ttk.Label(bar, text="all", width=9)
        self.upto_text.pack(side="left")
        self._drawn, self._upto = 0, None
        self.preview = tk.Label(self, background="#303034", anchor="center")
        frame = ttk.Frame(self, height=PREVIEW + 8)
        frame.pack(side="bottom", fill="x")
        frame.pack_propagate(False)
        self.preview.pack(in_=frame, fill="both", expand=True)
        self.preview.lift()
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, pady=(2, 0))
        t = self.tree = ttk.Treeview(body, columns=("eye", "order", "kind", "detail"), show="tree headings", selectmode="browse")
        for c, text, width, stretch, anchor in (("#0", "Layer", 170, True, "w"), ("eye", "", 24, False, "center"), ("order", "#", 38, False, "e"),
                                                ("kind", "kind", 62, False, "w"), ("detail", "detail", 130, True, "w")):
            t.heading(c, text=text)
            t.column(c, width=width, stretch=stretch, anchor=anchor, minwidth=20)
        t.tag_configure("off", foreground="#999999")
        t.tag_configure("mask", foreground="#2a5db0")
        sb = ttk.Scrollbar(body, command=t.yview)
        t.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        t.pack(fill="both", expand=True)
        t.bind("<Button-1>", self._click)
        t.bind("<<TreeviewSelect>>", self._picked)

    # ---- what the host asks for
    @property
    def only(self):
        return self.selected if self.only_var.get() else None

    @property
    def upto(self):
        """The number of the last layer to draw, None for all."""
        return self._upto

    def reset(self):
        """Another screen."""
        self.hidden, self.selected, self._upto, self._shape, self.rows = set(), None, None, None, {}
        self.only_var.set(False)
        self.tree.delete(*self.tree.get_children())
        self._keys, self._ids = {}, {}
        self._show(None)

    def due(self):
        """While a movie plays the list is only read a few times a second."""
        return time.monotonic() - self._last >= EVERY

    # ---- the list
    def fill(self, rows):
        self._last = time.monotonic()
        self.rows = {r["key"]: r for r in rows}
        self._drawn = max([r["order"] or 0 for r in rows], default=0)
        kids = {}
        for r in rows:
            kids.setdefault(r["parent"], []).append(r)
        order = []

        def walk(parent):
            for r in sorted(kids.get(parent, ()), key=lambda r: -r["place"]):
                order.append(r)
                walk(r["key"])
        walk(None)
        shape = [(r["key"], r["parent"]) for r in order]
        t = self.tree
        if shape != self._shape:
            closed = {self._keys[i] for i in self._all() if t.get_children(i) and not t.item(i, "open")}
            top = t.yview()[0]
            t.delete(*t.get_children())
            self._shape, self._keys, self._ids = shape, {}, {}
            for r in order:
                iid = t.insert(self._ids.get(r["parent"], ""), "end", open=r["key"] not in closed)
                self._keys[iid], self._ids[r["key"]] = r["key"], iid
            t.yview_moveto(top)
        for r in order:
            iid = self._ids[r["key"]]
            values = (HIDDEN if r["key"] in self.hidden else SHOWN, r["order"] or "", "mask" if r["mask"] else r["kind"], r["detail"])
            tags = ("off",) if not r["drawn"] else ("mask",) if r["mask"] else ()
            if (r["name"], values, tags) != r.get("was"):
                old = t.item(iid)
                if old["text"] != r["name"] or tuple(map(str, old["values"])) != tuple(map(str, values)) or tuple(old["tags"] or ()) != tags:
                    t.item(iid, text=r["name"], values=values, tags=tags)
        self.count.configure(text="%d drawn, %d in all" % (sum(1 for r in rows if r["order"] and r["drawn"]), len(rows)))
        self._quiet = True
        self.scale.configure(to=self._drawn)
        if self._upto is None:
            self.scale.set(self._drawn)
        self._quiet = False
        self._tell()
        if self.selected is not None:
            iid = self._ids.get(self.selected)
            if iid and t.selection() != (iid,):
                t.selection_set(iid)
            self._show(self.selected)

    def _all(self, parent=""):
        for i in self.tree.get_children(parent):
            yield i
            yield from self._all(i)

    def select(self, key, tell=False):
        """The layer was clicked in the picture (None: nothing was)."""
        self.selected = key
        iid = self._ids.get(key)
        if iid:
            self.tree.selection_set(iid)
            self.tree.see(iid)
        else:
            self.tree.selection_remove(*self.tree.selection())
        self._show(key)

    def toggle(self, key):
        self.hidden.symmetric_difference_update({key})
        self._changed()

    def show_all(self):
        self.hidden.clear()
        self.only_var.set(False)
        self._upto = None
        self._changed()

    # ---- the mouse
    def _click(self, e):
        iid = self.tree.identify_row(e.y)
        if iid and self.tree.identify_column(e.x) == "#1":
            self.toggle(self._keys[iid])
            return "break"
        return None

    def _picked(self, _e=None):
        sel = self.tree.selection()
        key = self._keys.get(sel[0]) if sel else None
        if key is None or key == self.selected:
            return
        self.selected = key
        self._show(key)
        self.on_select(key)
        if self.only_var.get():
            self._changed()

    def _slid(self, value):
        if self._quiet:
            return
        n = int(round(float(value)))
        upto = None if n >= self._drawn else n
        if upto != self._upto:
            self._upto = upto
            self._tell()
            self._changed()

    def _tell(self):
        self.upto_text.configure(text="all" if self._upto is None else "%d of %d" % (self._upto, self._drawn))

    def _changed(self):
        self._last = 0.0                                    # the next picture is read at once
        self.on_change()

    # ---- one layer alone
    def _show(self, key):
        img = self.picture(key) if key is not None else None
        if img is None:
            self._photo = None
            self.preview.configure(image="", text="" if key is None else "not drawn now", foreground="#aaaaaa")
            return
        room = max(self.preview.winfo_width() - 8, 100), PREVIEW
        k = min(room[0] / img.width, room[1] / img.height, 3.0)
        img = img.convert("RGB").resize((max(1, int(img.width * k)), max(1, int(img.height * k))), Image.BILINEAR)
        self._photo = ImageTk.PhotoImage(img)
        self.preview.configure(image=self._photo, text="")

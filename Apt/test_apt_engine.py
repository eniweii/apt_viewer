#!/usr/bin/env python3
"""Checks for apt_data (hashes, language tables) and the VM ops added with apt_engine. Run: python test_apt_engine.py"""
import struct
import sys

import apt_actions as AA
import apt_data
import apt_vm as VM

ok = True


def check(name, cond):
    global ok
    print(("PASS " if cond else "FAIL ") + name)
    ok = ok and cond


# hashes, checked against the game data: PERFORMBACK is the example in apt_scan, frontend_sfx is the class hash in the attrib dump
check("bstring_hash", apt_data.bstring_hash("PERFORMBACK") == 0x02D13D0B)
check("vlt_hash", apt_data.vlt_hash("frontend_sfx") == 0xE0B75B79)

# a language table with two strings: header, table (first entry (0, 0)), 8 bytes, then the strings
strings = [b"Hello", b"World!"]
hashes = sorted([apt_data.bstring_hash("A"), apt_data.bstring_hash("B")])
table_at = 0x1C
base = table_at + 8 * 3
pool = b"\0" * 0 + b"Hello\0World!\0"
raw = struct.pack("<5I", 0x39000, 0, 3, table_at, base) + b"Test\0\0\0\0" + b"\0" * (table_at - 28)
raw = raw[:table_at] + struct.pack("<II", 0, 0) + struct.pack("<II", hashes[0], 0) + struct.pack("<II", hashes[1], 6) + b"\0" * 8 + pool
open("_t.bin", "wb").write(raw)
t = apt_data.read_language("_t.bin")
check("language table (strings 8 bytes after the table)", t == {hashes[0]: b"Hello", hashes[1]: b"World!"})
import os
os.remove("_t.bin")

# VM ops: extends links prototypes, super calls the superclass, enumerate2 lists keys, getProperty reads a clip property
def run(insns, fr_this=None):
    vm = VM.VM(1)
    return vm, vm.run(insns, VM.Frame(fr_this or VM.Obj(), fr_this or VM.Obj(), None, None))


def I(op, args=None, body=None, target=None, note=""):
    return AA.Insn(0, op, args or [], target=target, body=body, note=note) if "body" in AA.Insn.__init__.__code__.co_varnames else AA.Insn(0, op, args or [], target=target)


vm = VM.VM(1)
sup, sub = VM.Func([], [], 0, 0, None, None, 0, "Sup"), VM.Func([], [], 0, 0, None, None, 1, "Sub")
vm.globals.props["Sup"], vm.globals.props["Sub"] = sup, sub
vm._run([AA.Insn(0, 0x96, [("str", "Sub")]), AA.Insn(1, 0x1C, []), AA.Insn(2, 0x96, [("str", "Sup")]), AA.Insn(3, 0x1C, []), AA.Insn(4, 0x69, [])],
        VM.Frame(vm.globals, vm.globals, None, None))
check("extends: prototype chain", sub.props["prototype"].proto is sup.props["prototype"] and sub.props["prototype"].props["constructor"] is sup)
inst = VM.Obj(proto=sub.props["prototype"])
check("super of a constructor", isinstance(vm._super_for(sub, inst), VM.SuperProxy) and vm._super_for(sub, inst).ctor is sup)
o = VM.Obj(); o.props["a"] = 1.0; o.props["length"] = 2.0
check("enumerate2 keys (no length)", vm._enum_keys(o) == ["a"])

# the engine feed: providers, the message queue, a user stub wins, an unfed native answers undefined and is listed
import os
import apt_engine

eng = apt_engine.Engine(os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_stuff", "apt_engine_map.json"))
evm = VM.VM(1)
eng.install(evm)
call = lambda obj, member, *args: evm.call(evm.globals.props[obj].props[member], evm.globals.props[obj], list(args))
check("GetStringHash", call("ScreenMessageTranslator", "GetStringHash", "SETVISIBLE") == apt_data.bstring_hash("SETVISIBLE"))
check("no message", call("ScreenMessageTranslator", "IsMessageAvailable") is False)
eng.post_message({"message": "SETVISIBLE", "level": 1, "mvClip": "mcX", "visible": 0})
check("message queued", call("ScreenMessageTranslator", "IsMessageAvailable") is True)
msg = call("ScreenMessageTranslator", "GetMessage")
check("message id and fields", evm.get_member(msg, "message") == apt_data.bstring_hash("SETVISIBLE") and evm.get_member(msg, "mvClip") == "mcX")
check("queue empty again", call("ScreenMessageTranslator", "IsMessageAvailable") is False)
check("widescreen 16x9", evm.get_member(call("CmdUtil", "GetWidescreen"), "widescreen") == 1)
eng.options["widescreen"] = False
check("widescreen 4x3", evm.get_member(call("CmdUtil", "GetWidescreen"), "widescreen") == 0)
evm.stubs["_global.CmdUtil.GetWidescreen()"] = {"widescreen": 1}
check("a stub wins over the provider", evm.get_member(call("CmdUtil", "GetWidescreen"), "widescreen") == 1)
obj, member = next((o, m) for o, ms in sorted(eng.members.items()) for m in ms if (o, m) not in eng.providers)
check("unfed native: undefined and listed", call(obj, member) is VM.UNDEF and "_global.%s.%s()" % (obj, member) in evm.externals)
check("ambiguous native is installed (GetCarList on CmdFECarLot)", "GetCarList" in eng.members.get("CmdFECarLot", []))

check("GetScreenName: id -> movie name (table of nfs.exe)", call("ScreenMessageTranslator", "GetScreenName", 4.0) == "PostRace" and call("ScreenMessageTranslator", "GetScreenName", 0.0) == "main")
check("GetScreenName: unknown id -> undefined", call("ScreenMessageTranslator", "GetScreenName", 1234.0) is VM.UNDEF)
# ~KEY localisation, GetYearInfo, GetLanguageList
import datetime


class FakeLang:
    table = {"COMMON_BACK": "BACK", "WM_TRI_CITY_BAY": "Tri-City Bay"}

    def text(self, key):
        return self.table.get(key)


loc = apt_engine.Engine(os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_stuff", "apt_engine_map.json"), language=FakeLang())
check("~KEY is replaced by the string of that name", loc.localize("~COMMON_BACK") == "BACK" and loc.localize("Go ~COMMON_BACK now") == "Go BACK now")
check("a key in no table stays, text without ~ is untouched", loc.localize("~NO_SUCH_KEY") == "~NO_SUCH_KEY" and loc.localize("plain") == "plain")
check("two keys in one text", loc.localize("~COMMON_BACK / ~WM_TRI_CITY_BAY") == "BACK / Tri-City Bay")
year = loc.year_info([])
check("GetYearInfo: max is this year (at least 2008), min a hundred years before", year == {"min": max(datetime.date.today().year, 2008) - 100, "max": max(datetime.date.today().year, 2008)})
langs = loc.language_list([])
check("GetLanguageList: the first 15 rows of the exe's language table", langs is not None and len(langs) == 15 and langs[0] == "ENGLISH" and langs[-1] == "NORWEGIAN" and len(set(langs)) == 15)
vm_l = VM.VM(1)
loc.install(vm_l)
res = vm_l.globals.props["cmdPCCreateAccount"].vm_call("GetYearInfo", [], vm_l)
check("GetYearInfo reaches the script as an object with min and max", res.vm_get("max") == year["max"] and res.vm_get("min") == year["min"])

# the car lot (needs the data folder: attrib dump and English tables; skipped without them)
data = apt_engine.build_default(None)
if data is not None and data.attrib is not None and data.language is not None:
    stock = data.carlot_stock()
    check("the shop stock is the 59 cars of car_list.fe_carlist", stock is not None and len(stock) == 59)
    check("GetRegions: American, European, Japanese as toggle entries", [(r["text"], r["regionEnum"], r["type"]) for r in data.carlot_regions([])] == [("American", 0, "Toggle"), ("European", 1, "Toggle"), ("Japanese", 2, "Toggle")])
    per = {}
    for n in (0, 1, 2):
        data.carlot_update_region([float(n)])
        per[n] = data.carlot_cars([])
    check("the three regions together list every stock car once (20 + 27 + 12)", sorted(len(v) for v in per.values()) == [12, 20, 27] and sum(len(v) for v in per.values()) == 59)
    check("entries carry index (position in the region list) and carName", all(c["index"] == i for v in per.values() for i, c in enumerate(v)) and all(isinstance(c["carName"], str) and c["carName"] for v in per.values() for c in v))
    names = [c["carName"] for v in per.values() for c in v]
    check("car names come from the language tables (Audi R8, Plymouth HEMI Cuda, Lexus IS F)", "Audi R8" in names and "Lexus IS F" in names and any("Cuda" in n and "Plymouth" in n for n in names))
    check("at least 56 of the 59 names resolve (Stingray '67, SLR 722 and GT500 '67 keys are not known)", sum(1 for (car, _r) in stock if data.car_name(car) != car) >= 56)
    data.carlot_update_region([3.0])
    check("region 3 holds no shop car", data.carlot_cars([]) == [])
else:
    print("SKIP car lot checks: no attrib dump / language tables in the data folder")

# CmdUtil.IsInputNecessary (0x808D10): true when the game has nothing pending, which is the case here
check("IsInputNecessary answers true, so the root hands keys to the screen", loc.providers[("CmdUtil", "IsInputNecessary")]([]) is True)

# menu trees: the slot table of nfs.exe (rows [item id, group, label hash]) feeds MenuTree.GetTreeData
if data is not None and data.language is not None and data.tree_groups:
    tree = lambda call, *a: data.providers[call]([float(x) for x in a])
    first = tree(("MenuTree", "GetTreeData"), 0x27)
    check("the pause tree starts with the Main list: Cars, GPS Map, Driver Skills, Challenge Series, Photo Mode, Quick Race, Online, Options", first is not None and [i["text"] for i in first["maItems"]] == ["Cars", "GPS Map", "Driver Skills", "Challenge Series", "Photo Mode", "Quick Race", "Online", "Options"])
    check("GetTreeData answers once per change, then undefined (the flag at +0x84 is cleared)", tree(("MenuTree", "GetTreeData"), 0x27) is None)
    check("items carry text, Enabled, id and data; length and selected are set", set(first["maItems"][0]) == {"text", "Enabled", "id", "data"} and first["length"] == 8 and first["selected"] == 1)   # the game opens every level on its second item
    cars = tree(("MenuTree", "GetTreeData"), 0x35)
    check("the customize tree starts with Garage, Shop, Visuals, Performance (the last two are built in code)", [i["text"] for i in cars["maItems"]] == ["Garage", "Shop", "Visuals", "Performance"])
    tree(("EventTranslator", "OnOptionSelected"), 0x8E)
    opened = tree(("MenuTree", "GetTreeData"), 0x35)
    check("a new level opens with the second item selected (Vinyls)", opened["selected"] == 1)
    check("selecting Visuals opens Paint, Vinyls, Aftermarket", [i["text"] for i in opened["maItems"]] == ["Paint", "Vinyls", "Aftermarket"])
    tree(("EventTranslator", "OnOptionSelected"), 0x92)
    check("selecting Aftermarket opens Body ... Exhaust", [i["text"] for i in tree(("MenuTree", "GetTreeData"), 0x35)["maItems"]] == ["Body", "Hood", "All Wheels", "Front Wheels", "Rear Wheels", "Spoiler", "Exhaust"])
    tree(("EventTranslator", "OnPadBack"))
    back = tree(("MenuTree", "GetTreeData"), 0x35)
    check("back returns to the level above with the item we came from selected", [i["text"] for i in back["maItems"]] == ["Paint", "Vinyls", "Aftermarket"] and back["selected"] == 2)
    tree(("EventTranslator", "OnOptionSelected"), 0x8D)
    check("a leaf (Shop) opens nothing", tree(("MenuTree", "GetTreeData"), 0x35) is None)
    # leaves that push a screen: Paint (0x91) under Visuals, the Hints and Tips topics (0xD5 ...) under Options > Hints and Tips (group 0x42)
    data.queue.clear()
    tree(("EventTranslator", "OnPadBack")); tree(("MenuTree", "GetTreeData"), 0x35); tree(("EventTranslator", "OnPadBack")); tree(("MenuTree", "GetTreeData"), 0x35)
    tree(("EventTranslator", "OnOptionSelected"), 0x8E); tree(("MenuTree", "GetTreeData"), 0x35)
    tree(("EventTranslator", "OnOptionSelected"), 0x91)
    paint = tree(("MenuTree", "GetTreeData"), 0x35)
    check("selecting Paint pushes PaintMenu and puts the tree in screen mode with Paint as its one item", [m.get("screenId") for m in data.queue] == [78.0] or [m.get("screenId") for m in data.queue] == [78])
    check("the screen level answers mbScreenMode true and one item", paint["mbScreenMode"] is True and [i["text"] for i in paint["maItems"]] == ["Paint"])
    tree(("EventTranslator", "OnPadBack"))
    check("back from a screen level posts POP for the level the screen was pushed to", data.queue[-1].get("level") == 10 and data.queue[-1]["message"] == apt_data.bstring_hash("POP"))
    check("the label whose hash is in no language table is the one of his screenshot (Hints and Tips)", data._label(0x824E664E) == "Hints and Tips")
    check("the 7 Hints and Tips topics map to the 7 fe_hints_tips collections", len({c for n, (name, c) in apt_engine.TREE_SCREEN_LEAVES.items() if name == "HintsTips"}) == 7)
    check("non-number arguments are ignored", tree(("MenuTree", "GetTreeData")) is None and tree(("MenuTree", "Busy")) is not False)
else:
    print("SKIP menu tree checks: no language tables in the data folder")

# PaintMenu: the regions and the paint types of a region (fixed lists of nfs.exe)
paint = apt_engine.Engine(os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_stuff", "apt_engine_map.json"))
slots = paint.paint_slots([])
check("PaintMenu lists 8 regions, All Regions first", slots["length"] == 8 and slots["0"]["text"] == "~CUST_PAINT_ALL_REGIONS" and slots["7"]["id"] == 7)
paint.paint_select([0.0])
check("selecting All Regions writes the paint type and hides the sample button", paint.calls == [("SetGroupText", ["~CUST_PAINT_GROUP_GLOSS"]), ("HideSampleCallout", [])])
for _ in range(6):
    paint.paint_cycle([])
check("the seventh body paint type is Pearl, then Gloss again", paint.calls[-1][1] == ["~CUST_PAINT_GROUP_PEARL"] and (paint.paint_cycle([]), paint.calls[-1][1])[1] == ["~CUST_PAINT_GROUP_GLOSS"])
for _ in range(5):
    paint.paint_cycle([])
paint.paint_select([4.0])
check("a wheel has 3 paint types: a type past the end becomes the first", paint.calls[-2] == ("SetGroupText", ["~CUST_PAINT_GROUP_CHROME"]))
paint.paint_select([1.0])
check("the body shows the sample button", paint.calls[-1] == ("ShowSampleCallout", []))

# the smaller screens and the UI sounds; without game data the texts are the hashes, the shapes are the same
eng = apt_engine.Engine(os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_stuff", "apt_engine_map.json"))
call = lambda o, m, *a: eng.providers[(o, m)](list(a))
grid = call("cmdChallenge", "GetDataGrid")
check("10 challenge series of 6 events, ids E800 + series + 10 * level", grid["NumElements"] == 10 and grid["Data"]["3"]["ID2"] == apt_data.bstring_hash("E823") and grid["Data"]["9"]["ImageHash"] == 0xE040DDA7)
check("the game puts both halves of the picture beside the challenge panel", [s for s in eng.sets if s[0].startswith("mGirl.")] == [("mGirl.mImageTop", "TextureHash", 0x29C51204), ("mGirl.mImageBottom", "TextureHash", 0x6F8CC986)])
eng.options["option"] = 13
data13 = call("cmdOptions", "GetData")["Data"]
check("the camera option is a toggle of 4", data13["Type"] == 0 and data13["ToggleData"]["length"] == 4 and data13["ToggleData"]["3"]["ID"] == 3)
eng.options["option"] = 3
check("moving a slider is answered with its percentage and kept", call("cmdOptions", "ValueChanged", 40.0) == {"PercentageLabel": "40%"} and call("cmdOptions", "GetData")["Data"]["Selected"] == 40)
check("every option of the menu has data", all(apt_engine.OPTION_CHOICES.get(n) or apt_engine.OPTION_SLIDERS.get(n) for n in apt_engine.OPTION_ITEMS.values()))
rows = call("cmdPCControllerConfig", "UpdateControllerConfigScreen")["RowsData"]
check("the controls list starts with the accelerator, second key W, and counts itself", rows["0"]["Text"] == "~GAME_ACTION_GAS" and rows["0"]["Secondary"] == "^W" and rows["length"] == len(rows) - 1 == 25)
check("the calibration has three pages of texts", all(set(call("cmdVideoCalibration", "Step%dScreenData" % n)) == {"Label", "LabelA", "LabelB", "LabelC"} for n in (1, 2, 3)) and "Step3ScreenData" in eng.members["cmdVideoCalibration"])


class Sounds:
    """An attrib dump with two sound sets, the second one the child of the first, and the common list."""
    entry = staticmethod(lambda name, n: {"fe_message": "0x%08X" % apt_data.bstring_hash(name), "sound_trigger": n})

    def name(self, key):
        return key

    def raw(self, _cls):
        e = self.entry
        return [{"name": "default_sounds", "hash": "a", "parent_hash": None, "values": {"up": e("SOUND_UP", 5), "ok": e("SOUND_ACCEPT", 6), "back": e("SOUND_BACK", 0)}},
                {"name": "paint", "hash": "b", "parent_hash": "a", "values": {"ok": e("SOUND_ACCEPT", 9)}},
                {"name": "common", "hash": "c", "parent_hash": None, "values": {"list": {"items": [e("SOUND_OTHER", 7), e("SOUND_BACK", 8)]}}}]


eng.attrib, heard = Sounds(), []
eng.on_sound = heard.append
check("a sound is looked up in the set of the screen, then in the common list", [eng.sound_trigger(n) for n in ("SOUND_UP", "SOUND_ACCEPT", "SOUND_OTHER", "SOUND_NONE")] == [5, 6, 7, 0])
check("a set that says silence is not overruled by the common list", eng.sound_trigger("SOUND_BACK") == 0)
paint_id = next(i for i, n in eng.screens.items() if n == "PaintMenu") if eng.screens else None
if paint_id is not None:
    eng.post_message({"message": "PUSH", "screenId": paint_id, "level": 10})
    check("a pushed screen brings its own set, the rest comes from the parent", [eng.sound_trigger(n) for n in ("SOUND_UP", "SOUND_ACCEPT")] == [5, 9])
    eng.post_message({"message": "POP", "level": 10})
    check("back from it the default set counts again", eng.sound_trigger("SOUND_ACCEPT") == 6)
call("CmdAudio", "PlaySound", "SOUND_UP"), call("CmdAudio", "PlaySound", "SOUND_BACK"), call("CmdAudio", "PlaySound")
check("PlaySound tells the viewer the trigger, silence it does not", heard == [5])

sys.exit(0 if ok else 1)

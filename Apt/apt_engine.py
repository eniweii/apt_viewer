"""
The natives nfs.exe registers into the apt scripts (_global.CmdUtil, _global.cmdFEHintsTipsScreen ...), fed with game data.

Which natives exist comes from apt_engine_map.json (Apt/game_stuff/engine_map.py reads them out of nfs.exe). Each one is installed in _global
as a native function with the owner path of the stub keys ("_global.cmdFEHintsTipsScreen.GetPageData()"), so a call is recorded in
vm.externals with its arguments. What a call answers, in this order:
  1. a stub the person wrote in apt_stubs.json for that key,
  2. a provider below, which answers from real data (the English string tables, the attrib dump, a viewer option),
  3. nothing: undefined, as before.
Only objects with at least one native proven in the exe are installed; names the scripts define themselves (gCT, gTransMan ...) are not touched.

Providers answer with JSON values (see apt_vm.from_json). Each says what it is sure of; what is an assumption is marked ASSUMED.
"""
import datetime
import json
import re
import os

import apt_data
import apt_vm as VM


class Engine:
    def __init__(self, engine_map, language=None, attrib=None, widescreen=True, hints_category="hints_career"):
        """engine_map: path of apt_engine_map.json; language: apt_data.Language; attrib: apt_data.Attrib."""
        data = json.load(open(engine_map))["objects"]
        # an object is installed when at least one of its natives is proven in the exe; natives the exe registers on two objects
        # (listed as ambiguous in the map) are installed too, unfed, so that calls to them are recorded
        self.members = {o: sorted(set(v["members"]) | set(v.get("ambiguous", []))) for o, v in data.items() if v.get("members")}
        self.language, self.attrib = language, attrib
        exe = os.path.join(os.path.dirname(os.path.abspath(engine_map)), "apt_exe_addresses.json")
        self.exe_tables = {t["name"]: t for t in json.load(open(exe)).get("tables", [])} if os.path.exists(exe) else {}
        self.options = {"widescreen": bool(widescreen), "hints_category": hints_category, "option": OPTION_FIRST}
        self.values = {}                      # Options: option number -> what the person set it to (kept over a reset, as in the game)
        self.on_sound = None                  # called with the trigger number of a UI sound (the viewer plays it, apt_sound.py)
        self.open_screens = {}                # overlay level -> screen name, from the PUSH and POP messages; the highest one picks the sound set
        names = os.path.join(os.path.dirname(os.path.abspath(engine_map)), "apt_screen_names.json")
        self.screens = {}                     # screen id -> movie name (first entry of an id wins, as in the exe's linear search)
        if os.path.exists(names):
            for it in json.load(open(names)):
                if it.get("name"):
                    self.screens.setdefault(it["id"], it["name"])
        self.calls = []                       # functions of a screen the game calls: (function, args); Runtime runs them after the tick (screen_call)
        self.sets = []                        # values the game writes into clips of a screen: (clip path, name, value) (screen_set)
        self.paint = {"slot": 0, "group": 0}  # PaintMenu: the selected region and the paint type shown for it
        self.queue = []                       # messages the game sends to the root movie (post_message)
        self.processing = True                # ScreenMessageTranslator's flag (byte at +0x3c in nfs.exe); its start value is ASSUMED to be on
        self.events = []                      # what the UI told the game: (name, args), capped; see UI_EVENTS
        self.loaded = []                      # CmdScreenManagement.MovieClipLoaded(name, level) calls
        self.main_screen_loaded = False
        self.series = 0                       # cmdChallenge: the series the screen shows
        self.carlot_region = 0                # CmdFECarLot.UpdateRegion: the region the shop lists
        self.tree_groups = self._tree_groups()  # menu tree levels from the slot table of nfs.exe: group id -> [(item id, label hash)]
        self.screen_ids = {v.lower(): k for k, v in self.screens.items()}      # screen name (lower case) -> id
        self.trees = {}                       # tree id -> {"stack": [[group, selected index]], "pending": bool}; see the tree section below
        self.active_tree = None               # the tree the UI asked data for last: OnOptionSelected & co carry no tree id, ASSUMED one tree on screen at a time
        if self.tree_groups:                  # MainMenu is an object of the TreeMenu script; the exe registers GetPauseTreeID for it (0x556880) but the map has no name for it
            self.members.setdefault("MainMenu", []).append("GetPauseTreeID")
        if "cmdVideoCalibration" in self.members:                              # its third step (0x57B790) is missing in the map
            self.members["cmdVideoCalibration"].append("Step3ScreenData")
        self.providers = {
            ("CmdUtil", "GetWidescreen"): self.get_widescreen,
            ("cmdChyron", "IsWidescreen"): lambda args: bool(self.options["widescreen"]),
            ("ScreenMessageTranslator", "GetStringHash"): self.get_string_hash,
            ("ScreenMessageTranslator", "GetScreenName"): self.get_screen_name,
            ("ScreenMessageTranslator", "IsMessageAvailable"): lambda args: bool(self.queue) and self.processing,
            ("ScreenMessageTranslator", "EnableProcessing"): self.enable_processing,
            ("CmdFECarLot", "GetRegions"): self.carlot_regions,
            ("CmdFECarLot", "GetCarList"): self.carlot_cars,
            ("CmdFECarLot", "UpdateRegion"): self.carlot_update_region,
            ("cmdPCCreateAccount", "GetYearInfo"): self.year_info,
            ("cmdLanguageSelect", "GetLanguageList"): self.language_list,
            ("CmdScreenManagement", "GetMovieClipLoaderLevel"): lambda args: LOADER_LEVEL,
            ("CmdScreenManagement", "GetMaxMovieClipLoaderLevels"): lambda args: LOADER_LEVEL_MAX,
            ("CmdScreenManagement", "MovieClipLoaded"): self.movie_clip_loaded,
            ("CmdScreenManagement", "MovieClipUnloaded"): lambda args: self.event("MovieClipUnloaded", args),
            ("CmdUtil", "MainScreenLoaded"): self.main_loaded,
            ("CmdUtil", "IsInputNecessary"): lambda args: True,
            ("EventTranslator", "OnScreenTick"): lambda args: VM.UNDEF,
            ("ScreenMessageTranslator", "GetMessage"): lambda args: self.queue.pop(0) if self.queue else None,
            ("MainMenu", "GetPauseTreeID"): lambda args: TREE_ID_PAUSE,
            ("CustMainMenu", "GetTreeID"): lambda args: TREE_ID_CUSTOMIZE,
            ("MenuTree", "GetTreeData"): self.tree_data,
            ("MenuTree", "Busy"): self.tree_busy,
            ("EventTranslator", "OnOptionSelected"): self.tree_open,
            ("EventTranslator", "OnTreePadRight"): self.tree_open,
            ("EventTranslator", "OnPadBack"): self.tree_back,
            ("EventTranslator", "OnPadLeft"): self.tree_back,
            ("EventTranslator", "OnOptionHighlighted"): lambda args: self.event("OnOptionHighlighted", args),
            ("cmdFEVisualPaint", "GetSlotInfo"): self.paint_slots,
            ("cmdFEVisualPaint", "SelectSlot"): self.paint_select,
            ("cmdFEVisualPaint", "CycleGroup"): self.paint_cycle,
            ("cmdFEHintsTipsScreen", "GetToggleData"): self.hints_toggle_data,
            ("cmdFEHintsTipsScreen", "GetPageData"): self.hints_page_data,
            ("CmdAudio", "PlaySound"): self.play_sound,
            ("cmdOptions", "GetData"): self.option_data,
            ("cmdOptions", "ValueChanged"): self.option_changed,
            ("cmdVideoCalibration", "Step1ScreenData"): lambda args: self.calibration(0),
            ("cmdVideoCalibration", "Step2ScreenData"): lambda args: self.calibration(1),
            ("cmdVideoCalibration", "Step3ScreenData"): lambda args: self.calibration(2),
            ("cmdPlayerProfile", "GetConfig"): self.profile,
            ("cmdLoadingScreen", "GetEventData"): self.mission_event,
            ("cmdPCControllerConfig", "UpdateControllerConfigScreen"): self.controls,
            ("cmdChallenge", "GetTickerText"): lambda args: {"tickerText": "~CHALLENGE_TICKER_0"},      # the game picks 0 to 4 by chance
            ("cmdChallenge", "GetCurrentSeries"): lambda args: self.series,
            ("cmdChallenge", "SetCurrentSeries"): self.set_series,
            ("cmdChallengeSummary", "GetPercent"): lambda args: {"Percent": 0},
        }
        for obj in ("cmdChallenge", "cmdChallengeSummary"):                    # both objects register the same two handlers (0x5AC290, 0x5B2990)
            self.providers[(obj, "GetDataGrid")] = lambda args, summary=obj.endswith("Summary"): self.challenge_grid(summary)
            self.providers[(obj, "IsProMode")] = lambda args: False
        for name in UI_EVENTS:
            self.providers[("EventTranslator", name)] = self.screen_event(name)

    # ---- install
    def install(self, vm):
        self.queue = []                                         # a reset of the movie starts with no message
        self.calls, self.sets, self.paint = [], [], {"slot": 0, "group": 0}
        self.processing, self.events, self.loaded, self.main_screen_loaded = True, [], [], False
        self.carlot_region = self.series = 0
        self.open_screens = {}
        self.trees, self.active_tree = {}, None
        for obj, members in self.members.items():
            o = VM.Obj(name="_global." + obj)
            for member in members:
                o.props[member] = VM.Native(self._native(obj, member), member)
            vm.globals.props[obj] = o

    def _native(self, obj, member):
        key = "_global.%s.%s()" % (obj, member)
        provider = self.providers.get((obj, member))

        def fn(vm, this, args):
            vm.external("call", key, args)
            s = vm.stub(key)
            if s is not VM.MISSING:
                return s
            if provider is not None:
                value = provider(args)
                if value is VM.UNDEF:                  # done, nothing to give back
                    return VM.UNDEF
                if value is not None:
                    return VM.from_json(value, key.rstrip("()"))
            vm.note("call %s (a native of the game, no data for it)" % key)
            return VM.UNDEF
        return fn

    # ---- the game's side
    def post_message(self, fields):
        """Queue a message for the root movie's loop (IsMessageAvailable / GetMessage). `message` is an id name like SETVISIBLE (hashed
        with bstring_hash); `texture` is a texture name, sent as textureHash. Other fields (level, mvClip, x, y, width, height, angle,
        text, visible, screenId ...) are passed as they are."""
        m = dict(fields)
        if isinstance(m.get("message"), str):
            m["message"] = apt_data.bstring_hash(m["message"])
        if isinstance(m.get("texture"), str):
            m["textureHash"] = apt_data.bstring_hash(m.pop("texture"))
        if m.get("message") == apt_data.bstring_hash("PUSH"):
            self.open_screens[m.get("level")] = self.screens.get(m.get("screenId"), "")
        elif m.get("message") == apt_data.bstring_hash("POP"):
            self.open_screens.pop(m.get("level"), None)
        self.queue.append(m)

    def screen_call(self, function, *args):
        """Queue a call of a function of a screen, as the game does with 0x542260(screen, "SetGroupText", 0, count, ...): the function is looked
        up in `_level0.<overlay>.Screen`; without it nothing happens."""
        self.calls.append((function, list(args)))
        return VM.UNDEF

    def screen_set(self, clip, name, value):
        """Queue a value the game writes into a clip of a screen (0x56AA90 for a texture, 0x57FD60 for a text); see Runtime.run_screen_calls."""
        self.sets.append((clip, name, value))

    # ---- providers
    def localize(self, text):
        """Text the way the game draws it: a `~KEY` is the string of that name in the language tables (bStringHash of the key without the `~`);
        a key that is in no table stays as it is. Checked: ~COMMON_BACK is BACK (Global), ~WM_TRI_CITY_BAY is Tri-City Bay (Frontend)."""
        if self.language is None or "~" not in text:
            return text
        return re.sub(r"~([A-Za-z0-9_]+)", lambda m: self.language.text(m.group(1)) or m.group(0), text)

    # ---- UI sounds
    def sound_trigger(self, name):
        """Trigger number of a sound name, 0 for silence. As the handler (0x80E220): the name's hash is looked for in the sound set of the screen on
        top (0x8095D0), and only when it is not in there in the common SoundMapping (0x8094D0). A set is a collection of attrib frontend_sfx and takes
        what it does not say itself from its parent; SOUND_SETS says which screen asks for which set."""
        sets = getattr(self, "_sound_sets", None)
        if sets is None and self.attrib is not None:
            sets = self._sound_sets = self._read_sound_sets()
        if not sets:
            return 0
        key = apt_data.bstring_hash(name) if isinstance(name, str) else int(name)
        top = self.open_screens[max(self.open_screens)] if self.open_screens else ""
        own = sets.get(SOUND_SETS.get(top, "default_sounds"), {})
        return own[key] if key in own else sets.get("SoundMapping", {}).get(key, 0)

    def _read_sound_sets(self):
        """{set: {hash of the sound name: trigger}} with the parents' entries filled in, and the common list as "SoundMapping"."""
        cols = {c["hash"]: c for c in self.attrib.raw("frontend_sfx")}
        out = {}
        for c in cols.values():
            chain, at = [], c
            while at is not None:
                chain.append(at)
                at = cols.get(at.get("parent_hash"))
            fields = {}
            for link in reversed(chain):
                fields.update(link["values"])
            out[self.attrib.name(c["name"])] = {int(v["fe_message"], 16): v["sound_trigger"] for v in fields.values() if isinstance(v, dict) and "sound_trigger" in v}
            for v in c["values"].values():
                if isinstance(v, dict) and "items" in v and v["items"] and "sound_trigger" in v["items"][0]:
                    out["SoundMapping"] = {int(i["fe_message"], 16): i["sound_trigger"] for i in v["items"]}
        return out

    def play_sound(self, args):
        name = args[0] if args and isinstance(args[0], str) else (self._int_arg(args, 0) if args else None)
        if name is None:
            return VM.UNDEF
        trigger = self.sound_trigger(name)
        self.event("PlaySound", [name, float(trigger)])
        if trigger and self.on_sound is not None:
            self.on_sound(trigger)
        return VM.UNDEF

    # ---- Options (cmdOptions)
    def option_data(self, args):
        """GetData (0x5867F0): {Data: {...}} of the one option the screen was opened for, built at 0x5865F0. Type 0 is a toggle (ToggleData holds the
        choices), 1 a slider (ToggleData has only its length, the range); option 5 has decibel labels instead of the percentage. The choices are the
        game's. What each option stands on in a new profile is ASSUMED: sliders full, toggles on the first choice."""
        n = self.options["option"]
        if n in OPTION_SLIDERS:
            top = OPTION_SLIDERS[n]
            now = min(self.values.get(n, top), top)
            data = {"Type": 1, "ToggleData": {"length": top}, "Selected": now, "PercentageLabel": self._percent(now)}
            if n == OPTION_DECIBEL:
                data.update(MinusDBLabel="-%ddb" % top, PlusDBLabel="+%ddb" % top)
        elif n in OPTION_CHOICES:
            choices = OPTION_CHOICES[n]
            data = {"Type": 0, "Selected": min(self.values.get(n, 0), len(choices) - 1),
                    "ToggleData": dict({str(i): {"Text": self._label(h), "ID": i} for i, h in enumerate(choices)}, length=len(choices))}
        else:
            return None
        return {"Data": data}

    def _percent(self, value):
        return (self.language.text(0x51A51E38) if self.language and self.language.text(0x51A51E38) else "{0:d}%").replace("{0:d}", "%d" % value)

    def option_changed(self, args):
        value = self._int_arg(args, 0)
        if value is None:
            return None
        self.values[self.options["option"]] = value
        return {"PercentageLabel": self._percent(value)}

    # ---- the smaller screens
    def calibration(self, step):
        """Step1ScreenData to Step3ScreenData (0x57B370, 0x57B570, 0x57B790): the texts of the three pages. The first page has a second version
        with monitor names of settings (preference 0x13A1 not 0); which one a PC shows is ASSUMED to be the short one."""
        return {k: self._label(h) if h else "" for k, h in zip(("Label", "LabelA", "LabelB", "LabelC"), CALIBRATION[step])}

    def profile(self, args):
        """GetConfig (0x591690). Without a signed-in player the handler has no name and answers "..." for the online numbers (0xB81150). That it is all
        of them but the name and the career numbers, and that a new career stands at 0, is ASSUMED."""
        out = dict.fromkeys(("RankedRaces", "RankedWins", "WinPercent", "WinStreak", "Achievements", "DisconnectPercent"), "...")
        out.update(PlayerName="", CareerCompletion="0", BountyLevel="0", TotalCash="0")
        return out

    def controls(self, args):
        """UpdateControllerConfigScreen (0x57AAC0): the texts of the screen and a row per action with its two keys, here the game's defaults on the
        keyboard and no game pad. The game counts 30 rows; the last five are menu keys without a label and are left out (ASSUMED)."""
        def key(code):
            return "^" + (self._label(KEY_LABELS[code]) if code in KEY_LABELS else KEY_PRINTED.get(code, ""))
        rows = {str(i): {"Text": "~" + name, "ID": i, "Primary": key(a), "Secondary": key(b)} for i, (name, a, b) in enumerate(CONTROL_ROWS)}
        out = {"RowsData": dict(rows, length=len(rows)), "InitialPosition": 0, "SelectedPadIndex": 0, "SelectedDeviceType": 0, "NumGamePads": 0,
               "PadIndexOptions": {"Keyboard": {"Text": self._label(0xF9470538), "ID": 0, "Data": 0}}}
        for name, h in (("DefaultString", 0x57198FFF), ("DoneString", 0x8CD6BD6D), ("ClearString", 0x99DF4418), ("PrimaryString", 0x85C36CD5),
                        ("SecondaryString", 0x9A1F9479), ("TipString", 0xB59F661E), ("KeyToBindString", 0xC843C6C4)):
            out[name] = self._label(h)
        return out

    def mission_event(self, args):
        """GetEventData (0x57BDB0): place and time of the mission that is loading, the strings Mission_Location_<event> and Mission_Time_<event>.
        Which mission is loading only the running game knows: the first one with a text is shown (ASSUMED)."""
        if self.language is None:
            return None
        for n in range(1000):
            place = self.language.text("Mission_Location_E%03d" % n)
            if place:
                return {"eventName": place, "eventDesc": self.language.text("Mission_Time_E%03d" % n) or ""}
        return None

    def set_series(self, args):
        n = self._int_arg(args, 0)
        if n is not None:
            self.series = n
        return VM.UNDEF

    def challenge_grid(self, summary):
        """GetDataGrid (0x5AC290): 10 series with title, picture and the ids of their 6 events (E800 + series + 10 * level). ASSUMED: every event is
        unlocked, so the screen shows all of them, and none is completed yet. The game also puts the big picture beside the panel, in two halves
        (0x5AC0C0 and 0x5AC580, textures of CHALDYNAMICTEXTURES.BUN): here the ones of the solo mode, not Pro or versus."""
        if summary:
            pictures = (("rightMover.mImage", "SUMMARY_GIRL_545X720"),)
        else:
            pictures = (("mGirl", "MAINGIRL"),)
            self.screen_set("mGirl2", "_visible", False)
            self.screen_set("rightMover.mHelpButton.mModeHelp", "text", "~CHAL_VERSUS")
        for clip, texture in pictures:
            for half in ("Top", "Bottom"):
                self.screen_set("%s.mImage%s" % (clip, half), "TextureHash", apt_data.bstring_hash("%s_%s" % (texture, half.upper())))
        rows = {}
        for s in range(CHALLENGE_SERIES):
            row = {"Title": "~CHALLENGE_SERIES_TITLE%d" % s, "ImageHash": apt_data.bstring_hash("CHALLENGE_SERIES_IMAGE%d" % s)}
            for level in range(CHALLENGE_LEVELS):
                row["ID%d" % level] = apt_data.bstring_hash("E%d" % (800 + s + 10 * level))
                row["ID%dUNLOCKED" % level], row["ID%dRECENTLYUNLOCKED" % level] = True, False
                row["completed%d" % level] = row["dominated%d" % level] = False
            rows[str(s)] = row
        return {"NumElements": CHALLENGE_SERIES, "Data": rows, "ProUnlocked": False}

    # ---- car lot (the shop): stock from the attrib dump, names from the language tables
    CAR_REGIONS = ((0, "CAR_REGION_AMERICAN"), (1, "CAR_REGION_EUROPEAN"), (2, "CAR_REGION_JAPANESE"))

    def car_frontend(self, car):
        """The `frontend` collection of a car (its pvehicle row points at it): cost, region, manufacturer."""
        pv = self.attrib.collections("pvehicle").get(car)
        ref = pv.get("frontend") if pv else None
        name = ref.get("collection") if isinstance(ref, dict) else None
        return name, self.attrib.collections("frontend").get(name, {})

    CAR_MAKES = ("ALFA_ROMEO", "ASTON_MARTIN", "AUDI", "BMW", "BUGATTI", "CADILLAC", "CHEVROLET", "CORVETTE", "CHRYSLER", "DODGE", "FERRARI", "FORD", "HONDA", "HUMMER",
                 "JAGUAR", "KOENIGSEGG", "LAMBORGHINI", "LEXUS", "LOTUS", "MASERATI", "MAZDA", "MCLAREN", "MERCEDES", "MERCEDES_BENZ", "MITSUBISHI", "NISSAN",
                 "PAGANI", "PLYMOUTH", "PONTIAC", "PORSCHE", "RENAULT", "SHELBY", "SUBARU", "TOYOTA", "VOLKSWAGEN", "VOLVO", "AC", "AMC", "MINI", "OPEL", "SEAT")

    def car_name(self, car):
        """The name the lists show: the string CARNAME_<MAKE>_<MODEL> of the language tables (nfs.exe has the formats CARNAME_%s_%s and CARNAME_%s_%s_EUROPE),
        MODEL being the car's frontend collection in capitals ("AUDI_R8" = Audi R8). The tables hold hashes only, so the make is found by trying the makes
        of the game (CAR_MAKES); ASSUMED: the full name is what the list shows. Some cars also have CARNAME_<MODEL>_SHORT. Without a hit: the car's own name."""
        name, _fe = self.car_frontend(car)
        if not name or self.language is None:
            return car
        model = name.upper()
        for make in self.CAR_MAKES:
            text = self.language.text("CARNAME_%s_%s" % (make, model))
            if text:
                return text
        return self.language.text("CARNAME_%s_SHORT" % model) or car

    def carlot_stock(self):
        """The cars of the shop: fe_carlist.StockCars (59) of the attrib class car_list, with the region of each (0 American, 1 European, 2 Japanese)."""
        if self.attrib is None:
            return None
        stock = self.attrib.collections("car_list").get("fe_carlist", {}).get("StockCars")
        return [(it["collection"], self.car_frontend(it["collection"])[1].get("Region")) for it in stock["items"]] if isinstance(stock, dict) else None

    def carlot_regions(self, args):
        """GetRegions: one toggle entry per region, in the order of the enum. ASSUMED: the three regions that have stock (region 3 holds only vehicles that are not for sale)."""
        if self.language is None:
            return None
        return [{"index": i, "type": "Toggle", "text": self.language.text(key) or key, "regionEnum": n} for i, (n, key) in enumerate(self.CAR_REGIONS)]

    def carlot_cars(self, args):
        """GetCarList: the stock of the selected region, entries {index, carName}; `index` is the position CarHighlighted/CarSelected get back."""
        stock = self.carlot_stock()
        if stock is None:
            return None
        return [{"index": i, "carName": self.car_name(car)} for i, (car, _r) in enumerate(c for c in stock if c[1] == self.carlot_region)]

    def carlot_update_region(self, args):
        self.carlot_region = int(VM.to_number(args[0])) if args else 0
        return VM.UNDEF

    def year_info(self, args):
        """GetYearInfo (0x71F5B0): GetLocalTime, the year but at least 2008; max is that year and min is a hundred years before."""
        year = max(datetime.date.today().year, 2008)
        return {"min": year - 100, "max": year}

    def language_list(self, args):
        """GetLanguageList (0x539520) hands over the language names the game has built at run time (a count and a pointer array in its screen object).
        ASSUMED: those are the first 15 rows of the exe's language table (ENGLISH ... NORWEGIAN); the screen has 15 option fields (mMaxMenuOptions)
        and the table's next rows repeat ENGLISH and add the Asian languages."""
        table = self.exe_tables.get("languages")
        return [row[2] for row in table["entries"][:15]] if table else None

    def event(self, name, args=()):
        """A call the UI makes to tell the game something; kept for the viewer (the game's own reaction is not part of the UI)."""
        self.events.append((name, [VM.to_str(a) for a in args]))
        del self.events[:-200]
        return VM.UNDEF

    def enable_processing(self, args):
        """The handler (0x5393b0) stores its boolean argument in the translator; IsMessageAvailable (0x5393d0) is true only when the queue is not
        empty AND that flag is set. The root clears it after a PUSH and waits for the screen to say it is ready."""
        self.processing = bool(args) and VM.truthy(args[0])
        return VM.UNDEF

    def movie_clip_loaded(self, args):
        self.loaded.append((VM.to_str(args[0]) if args else "", VM.to_number(args[1]) if len(args) > 1 else 0.0))
        return self.event("MovieClipLoaded", args)

    def main_loaded(self, args):
        self.main_screen_loaded = True                          # the handler (0x806190) sets a flag in the game's screen manager
        return self.event("MainScreenLoaded", args)

    def screen_event(self, name):
        """OnEnterComplete, OnExitComplete and OnScreenDestructed set the translator's flag again (0x8065d0, 0x8065f0, 0x806630) and tell the game;
        OnScreenConstructed and OnScreenDestructing only tell the game."""
        def run(args):
            if name in UI_EVENTS_ENABLING:
                self.processing = True
            return self.event(name, args)
        return run

    def get_string_hash(self, args):
        """The id of a screen message: the same bstring_hash the messages carry (the scripts compare msg.message with it)."""
        return apt_data.bstring_hash(VM.to_str(args[0])) if args else None

    def get_screen_name(self, args):
        """Movie name (without extension) of a screen id: the table in nfs.exe (apt_screen_names.json, 95 screens). The root movie loads name + ".swf"."""
        if not args:
            return None
        n = VM.to_number(args[0])
        return self.screens.get(int(n)) if n == n else None

    def get_widescreen(self, args):
        """Object with widescreen: 1 for 16x9, 0 for 4x3 (the handler in nfs.exe sets exactly this one property; the value is the viewer option)."""
        return {"widescreen": 1 if self.options["widescreen"] else 0}

    # ---- menu trees (MenuTree.GetTreeData and the events of NFS_Tree): the levels come from the slot table of nfs.exe
    def _tree_groups(self):
        """The slot table (0xCB9140, 254 rows) is the table of the tree menus. Row: [item id, group, label hash, 0, 0]; a group is one level of a tree,
        its rows are the items in the order the tree shows them (checked against the game: group 0x11 is the Main list Cars ... Options, 0x8E is
        Paint, Vinyls, Aftermarket, 0x92 is Body ... Exhaust). The first three rows (group 7 and 8, no label) are not items. An item opens the group
        with its own id when there is one (0x2D Options -> group 0x2D, 0x92 Aftermarket -> group 0x92); the other items are leaves, where the game
        does something else (pushes a screen)."""
        table = self.exe_tables.get("slot table")
        groups = {}
        for item, group, label, _, _ in (table or {}).get("entries", ()):
            if int(label, 16):
                groups.setdefault(int(group, 0), []).append((int(item, 0), int(label, 16)))
        return groups

    def tree_items(self, group):
        """Items of a level: the rows of the table plus the ones the code adds. Visuals (0x8E) and Performance (0x8F) are built in code (0x5897BD,
        0x589819: node(id, text of the label hash)); that they come after the table rows of the Cars level is ASSUMED from the game's order."""
        rows = list(self.tree_groups.get(group, ())) + list(TREE_CODE_ITEMS.get(group, ()))
        return [r for r in rows if r[0] not in TREE_HIDDEN_ITEMS]

    def _first_selected(self, group):
        """Index highlighted when a level opens. ASSUMED 1 (the second item) from the game: Main starts on GPS Map, Cars on Shop, Visuals on Vinyls, Aftermarket on Hood."""
        return 1 if len(self.tree_items(group)) > 1 else 0

    def _tree(self, tree_id):
        t = self.trees.get(tree_id)
        if t is None and tree_id in TREE_ROOTS and self.tree_groups:
            t = self.trees[tree_id] = {"stack": [[TREE_ROOTS[tree_id], self._first_selected(TREE_ROOTS[tree_id]), None]], "pending": True}      # the exe sets the screen's data flag (+0x84) when it builds the tree
        return t

    @staticmethod
    def _int_arg(args, i):
        n = VM.to_number(args[i]) if len(args) > i else float("nan")
        return int(n) if n == n and abs(n) < 1e9 else None

    def tree_data(self, args):
        """GetTreeData (0x80BAF0): undefined unless the game has new data (flag +0x84), which the call clears; else {maItems, length, selected, mbScreenMode},
        each item {text, Enabled, id, data} as built at 0x808EC0 (data is -1 for the items seen). ASSUMED: every item is enabled, mbScreenMode is false."""
        tree_id = self._int_arg(args, 0)
        t = self._tree(tree_id) if tree_id is not None else None
        if t is None or not t["pending"]:
            return None
        t["pending"] = False
        self.active_tree = tree_id
        group, selected, screen_label = t["stack"][-1]
        rows = [(group, screen_label)] if screen_label is not None else self.tree_items(group)      # a screen level has one item, the leaf: its text is the newest lookback
        items = [{"text": self._label(h), "Enabled": True, "id": i, "data": -1} for i, h in rows]
        return {"maItems": items, "length": len(items), "selected": selected, "mbScreenMode": screen_label is not None}

    def _label(self, label_hash):
        text = self.language.text(label_hash) if self.language else None
        return text if text is not None else TREE_LABELS.get(label_hash, "0x%08X" % label_hash)

    def tree_busy(self, args):
        tree_id = self._int_arg(args, 0)
        t = self._tree(tree_id) if tree_id is not None else None
        if t is not None:
            t["busy"] = len(args) > 1 and VM.truthy(args[1])
        return VM.UNDEF

    def tree_open(self, args):
        """OnOptionSelected / OnTreePadRight (id, data): an item with a group of its own opens it (the script then asks for the data again and slides).
        A leaf in TREE_SCREEN_LEAVES pushes its screen and the tree goes to screen mode (the list gives way to the screen, the lookbacks stay).
        Other leaves only go to the event log: what the game does there is not known yet."""
        self.event("OnOptionSelected", args)
        t = self.trees.get(self.active_tree)
        item = self._int_arg(args, 0)
        if t is None or item is None:
            return VM.UNDEF
        here = self.tree_items(t["stack"][-1][0]) if t["stack"][-1][2] is None else []
        index = next((n for n, (i, _) in enumerate(here) if i == item), None)
        if index is None:
            return VM.UNDEF
        if item in self.tree_groups:
            t["stack"][-1][1] = index
            t["stack"].append([item, self._first_selected(item), None])
            t["pending"] = True
        elif item in TREE_SCREEN_LEAVES and self.screen_ids.get(TREE_SCREEN_LEAVES[item][0].lower()) is not None:
            name, category = TREE_SCREEN_LEAVES[item]
            if name == "Options":
                self.options["option"] = category
            elif category:
                self.options["hints_category"] = category
            t["stack"][-1][1] = index
            t["stack"].append([item, 0, here[index][1]])
            t["pending"] = True
            self.post_message({"message": "PUSH", "screenId": self.screen_ids[name.lower()], "level": TREE_SCREEN_LEVEL})
        return VM.UNDEF

    def tree_back(self, args):
        """OnPadBack / OnPadLeft: one level up, with the item we came from selected (ASSUMED). At the top the game leaves the screen: not done here."""
        self.event("OnPadBack", args)
        t = self.trees.get(self.active_tree)
        if t is not None and len(t["stack"]) > 1:
            if t["stack"].pop()[2] is not None:
                self.post_message({"message": "POP", "level": TREE_SCREEN_LEVEL})
            t["pending"] = True
        return VM.UNDEF

    # ---- PaintMenu (cmdFEVisualPaint)
    def paint_slots(self, args):
        """GetSlotInfo (0x54F1E0): {0: {id, text, type}, ..., length}; id is the position in the list, which SelectSlot gets back. The constructor of the
        game's screen (0x598F30) takes one of four fixed lists, by the car: 0xCBABD4, with a spoiler 0xCBAC70, and for cars whose bumpers have their own
        paint 0xCBACB8, with a spoiler 0xCBAC10. There is no car here, so the list is the last one: it has every region and is the game's own
        fallback."""
        out = {str(i): {"id": i, "text": label, "type": "Paint Slot"} for i, (_slot, _region, label) in enumerate(PAINT_SLOTS)}
        out["length"] = len(PAINT_SLOTS)
        return out

    def _paint_groups(self):
        return PAINT_GROUPS_WHEEL if PAINT_SLOTS[self.paint["slot"]][1] in PAINT_WHEEL_REGIONS else PAINT_GROUPS_BODY

    def paint_select(self, args):
        """SelectSlot (0x569620 -> 0x569380): a wheel region has 3 paint types, the others 7; a type past the end becomes the first. Then the game writes the
        type at the Y button (SetGroupText) and shows the sample button except for All Regions and for wheels without paint. ASSUMED: a car without
        paint of its own, so no region starts on another type and the text is never MULTIPLE."""
        n = self._int_arg(args, 0)
        if n is None or not 0 <= n < len(PAINT_SLOTS):
            return VM.UNDEF
        self.paint["slot"] = n
        if self.paint["group"] >= len(self._paint_groups()):
            self.paint["group"] = 0
        region = PAINT_SLOTS[n][1]
        self.screen_call("SetGroupText", self._paint_groups()[self.paint["group"]])
        return self.screen_call("HideSampleCallout" if region == PAINT_ALL_REGIONS or region in PAINT_WHEEL_REGIONS else "ShowSampleCallout")

    def paint_cycle(self, args):
        """CycleGroup (0x569690 -> 0x569180): the next paint type, after the last one the first."""
        self.paint["group"] = (self.paint["group"] + 1) % len(self._paint_groups())
        return self.screen_call("SetGroupText", self._paint_groups()[self.paint["group"]])

    def _hints(self):
        """The items of the hints category in use: [{subject, text, picture}] from attrib fe_hints_tips and the string tables.
        ASSUMED: the game shows one category at a time and the toggle options are its subjects in order (ID = index)."""
        if self.attrib is None or self.language is None:
            return None
        col = self.attrib.collections("fe_hints_tips").get(self.options["hints_category"])
        if not col:
            return None
        out = []
        for it in col.get("content", {}).get("items", []):
            out.append({"subject": self.language.text(int(it["subject_hal_id"], 16)) or "",
                        "text": self.language.text(int(it["text_hal_id"], 16)) or "", "picture": it.get("picture", "")})
        return out

    def hints_toggle_data(self, args):
        items = self._hints()
        if items is None:
            return None
        return {"Text": "", "ID": 0, "Content": [{"Text": it["subject"], "ID": i} for i, it in enumerate(items)]}

    def hints_page_data(self, args):
        items = self._hints()
        if items is None or not args:
            return None
        try:
            it = items[int(VM.to_number(args[0]))]
        except (IndexError, ValueError):
            return None
        # the exe also sets hash and imageHash from the picture name (format strings "%s%d"): how the number is made is not decoded yet
        return {"Text": it["text"], "picture": it["picture"]}


LOADER_LEVEL, LOADER_LEVEL_MAX = 400, 450                      # the two constants returned by the handlers at 0x806540 and 0x806550
TREE_ID_PAUSE, TREE_ID_CUSTOMIZE = 0x27, 0x35                  # returned by the handlers at 0x5367C0 (MainMenu.GetPauseTreeID) and 0x5367D0 (CustMainMenu.GetTreeID)
TREE_ROOTS = {TREE_ID_PAUSE: 0x11, TREE_ID_CUSTOMIZE: 0x8B}    # first level of each tree: ASSUMED from the game's Main list (career, group 0x11) and the Cars list (0x8B)
TREE_CODE_ITEMS = {0x8B: ((0x8E, 0xA56C372E), (0x8F, 0x28A85C99))}    # Visuals, Performance
TREE_HIDDEN_ITEMS = (0x36,)                                    # Exit: ASSUMED hidden on PC, the game's Main list has 8 items and ends with Options
TREE_SCREEN_LEAVES = {0x91: ("PaintMenu", None)}               # leaf item id -> (screen it pushes, hints category); the exe does this in the event handler 0x54A9C0, the pairs are ASSUMED from the item and screen names
TREE_SCREEN_LEAVES.update({0xD5 + n: ("HintsTips", c) for n, c in enumerate(("hints_hud", "hints_pursuits", "hints_career", "hints_heroicdriving", "hints_online", "hints_quickrace", "hints_customization"))})    # Hints and Tips topics, in the order of the table and of the 7 collections of fe_hints_tips
OPTION_ITEMS = dict([(0x4D, 11), (0x4E, 12), (0x4F, 13), (0x52, 16), (0x54, 18), (0x55, 19), (0x56, 3), (0x57, 2), (0x58, 4), (0x59, 6), (0x5A, 40), (0x5C, 8)]
                    + [(0x7F + n, 21 + n) for n in range(11)])  # leaf item id -> number of the option (the switch at 0x587A04). The graphics rows, Transmission, Units, Camera, Audio Mode and Audio Quality fit by their choices; the others are ASSUMED (the volume sliders all look alike)
TREE_SCREEN_LEAVES[0x44] = ("PCControllerConfig", None)       # Controls > Configuration: ASSUMED from the names
TREE_SCREEN_LEAVES.update({item: ("Options", n) for item, n in OPTION_ITEMS.items()})
OPTION_FIRST = 3                                               # the option shown when the Options screen is opened by itself: ASSUMED, a volume slider
OPTION_DECIBEL = 5
OPTION_SLIDERS = {3: 100, 4: 100, 5: 2, 6: 100, 21: 100, 40: 100, 41: 100}    # option number -> range
_OFF, _ON, _LOW, _MED, _HIGH = 0x70DFE5C2, 0x417B2604, 0x70DFDA39, 0x31BFE5C8, 0x8CD8D487
OPTION_CHOICES = {2: (0x5030D93E, 0x8B1F0D4E), 7: (_OFF, _ON), 8: (_LOW, _HIGH), 11: (0xF6B4490E, 0x317D3005), 12: (0xBF04A5DE, 0x96EFE30F),
                  13: (0x74A70CDA, 0xD6BEEFD9, 0xAE40CD85, 0x9224C6A8), 14: (_OFF, _ON, 0x85D90364), 15: (_OFF, _ON), 16: (_OFF, _ON), 17: (_OFF, _ON),
                  18: (_OFF, _ON), 19: (_OFF, _ON), 22: (0x606FBFCD, 0x606FBFCE, 0x606FBFCF, 0x606FBFD0), 23: (0x358F0FC5, 0x863CBE09, 0x63E87A9B),
                  24: (_OFF, _ON), 25: (_LOW, _MED, _HIGH), 26: (_OFF, _LOW, _MED, _HIGH), 27: (_OFF, _LOW, _MED, _HIGH), 28: (_LOW, _MED, _HIGH),
                  29: (_OFF, _LOW, _MED, _HIGH), 30: (_OFF, _LOW, _HIGH), 31: (_OFF, _ON), 35: (_OFF, _ON), 39: (_OFF, _ON)}    # option number -> labels, in the order of the exe
CALIBRATION = ((0x1FB65DB4, 0x1FB65DB5, 0, 0), (0x0ED79B6B, 0x6B9B25AB, 0x6B9B25AC, 0x6B9B25AD), (0xE099EE76, 0x6B9B25AB, 0x6B9B25AC, 0x6B9B25AD))
CHALLENGE_SERIES, CHALLENGE_LEVELS = 10, 6
CONTROL_ROWS = (("GAME_ACTION_GAS", 0xC8, 0x11), ("GAME_ACTION_BRAKE", 0xD0, 0x1F), ("GAME_ACTION_STEERLEFT", 0xCB, 0x1E),
                ("GAME_ACTION_STEERRIGHT", 0xCD, 0x20), ("GAME_ACTION_HANDBRAKE", 0x39, 0xB8), ("GAME_ACTION_GAMEBREAKER", 0x2D, 0x30),
                ("GAME_ACTION_NOS", 0x31, 0x38), ("GAME_ACTION_SHIFTDOWN", 0x1D, 0x9D), ("GAME_ACTION_SHIFTUP", 0x2A, 0x36),
                ("GAME_ACTION_SHIFTFIRST", 0x02, 0x00), ("GAME_ACTION_SHIFTSECOND", 0x03, 0x00), ("GAME_ACTION_SHIFTTHIRD", 0x04, 0x00),
                ("GAME_ACTION_SHIFTFOURTH", 0x05, 0x00), ("GAME_ACTION_SHIFTFIFTH", 0x06, 0x00), ("GAME_ACTION_SHIFTSIXTH", 0x07, 0x00),
                ("GAME_ACTION_SHIFTREVERSE", 0x00, 0x00), ("GAME_ACTION_SHIFTNEUTRAL", 0x00, 0x00), ("GAME_ACTION_RESET", 0x13, 0xC7),
                ("CAM_ACTION_CHANGE", 0x2E, 0xD2), ("CAM_ACTION_LOOKBACK", 0x2F, 0x52), ("HUD_ACTION_MESSENGER", 0x32, 0x00),
                ("HUD_ACTION_PAD_LEFT", 0x22, 0x00), ("HUD_ACTION_RACE_NOW", 0x0F, 0x00), ("HUD_ACTION_SCREENSHOT", 0x00, 0x00),
                ("HUD_ACTION_PAUSEREQUEST", 0x01, 0x00))    # nfs.exe 0xCC5528, 52 bytes a row: action (its label is the string of that name), default first and second key as scan codes
KEY_LABELS = {0x0F: 0x8FDE18FB, 0x1D: 0xCBD7BEF1, 0x2A: 0xE771B94E, 0x36: 0xF570AD14, 0x38: 0x8B9CD6F1, 0x39: 0xFFBE6990, 0x52: 0x74A5E7D9,
              0x9D: 0x5562BC37, 0xB8: 0x8BA02137, 0xC7: 0x8B9AE10D, 0xC8: 0x59B165C9, 0xCB: 0x8B9CE72F, 0xCD: 0xFFA894A2, 0xD0: 0x8B98B0DC,
              0xD2: 0xE01DBD99}    # scan code -> label (0x65B530); the other keys show what is printed on them
KEY_PRINTED = dict(zip(range(0x02, 0x0C), "1234567890"))
for _first, _row in ((0x10, "QWERTYUIOP"), (0x1E, "ASDFGHJKL"), (0x2C, "ZXCVBNM")):
    KEY_PRINTED.update(zip(range(_first, _first + len(_row)), _row))
KEY_PRINTED[0x01] = "Esc"                                      # the game asks Windows for the name of these keys (GetKeyNameText)
SOUND_SETS = {"TreeMenu": "expanding_tree_0", "TreeMenu_Customize": "tree_carheaven", "Dialog": "dialog", "PaintMenu": "paint", "PerformanceTuning": "perf_tuning",
              "VinylSelectMenu": "cars_vinyls_select", "VinylPaintMenu": "cars_vinyl_paint", "VinylTransformMenu": "cars_vinyl_transform",
              "AutosculptMenu": "cars_aftermarket_autosculpt", "ChallengeSeries": "challenge"}    # the set names are pushed in the exe (0x5650B6, 0x547AEE, 0x567856, 0x550CB4, 0x53DF45, 0x53E125, 0x53E0D3, 0x53E295, 0x5B7B35); every other screen has default_sounds (0x80D593). Which screen the vinyl, sculpt and challenge ones belong to is ASSUMED from the names
TREE_LABELS = {0x824E664E: "Hints and Tips"}                   # labels whose hash is in none of the language tables: the text is the one in his game screenshot (ASSUMED); 0x3C26D196, 0x7D975F9D, 0x9B1EB517, 0xCB3AA30C, 0xD0C6E951 (Online levels) are still unknown
TREE_SCREEN_LEVEL = 10                                         # level (OVERLAY_n) a leaf screen is pushed to: ASSUMED, any free one
PAINT_ALL_REGIONS, PAINT_WHEEL_REGIONS = 13, (1, 2)
PAINT_SLOTS = ((0x08, 13, "~CUST_PAINT_ALL_REGIONS"), (0x08, 0, "~CUST_SLOT_BODY"), (0x4E, 7, "~CUST_SLOT_HOOD"), (0x12, 4, "~CUST_REGION_FRONT_BUMPER"),
               (0x5F, 1, "~CUST_SLOT_FRONT_WHEELS"), (0x60, 2, "~CUST_SLOT_REAR_WHEELS"), (0x14, 5, "~CUST_REGION_REAR_BUMPER"),
               (0x5B, 9, "~CUST_SLOT_SPOILER"))                # nfs.exe 0xCBAC10, 8 rows: car part slot (for the camera), paint region, label
PAINT_GROUPS_BODY = tuple("~CUST_PAINT_GROUP_" + n for n in ("GLOSS", "CHROME", "MATTE", "METALLIC", "CANDY", "IRIDESCENT", "PEARL"))    # 0x12AB114, filled at 0xB48FF0 (body_gloss ... body_pearl)
PAINT_GROUPS_WHEEL = tuple("~CUST_PAINT_GROUP_" + n for n in ("CHROME", "MATTE", "METALLIC"))    # 0x12AB14C, filled at 0xB490B0 (wheel_chrome, wheel_matte, wheel_metallic)
UI_EVENTS_ENABLING = ("OnEnterComplete", "OnExitComplete", "OnScreenDestructed")
UI_EVENTS = UI_EVENTS_ENABLING + ("OnScreenConstructed", "OnScreenDestructing")


def build(engine_map, lang_dir=None, attrib_dump=None, names=None, widescreen=True, hints_category="hints_career"):
    """An Engine from the paths the viewer was given; data that is not given is simply not available (calls then answer undefined)."""
    language = apt_data.Language(lang_dir) if lang_dir else None
    attrib = apt_data.Attrib(attrib_dump, names) if attrib_dump else None
    return Engine(engine_map, language, attrib, widescreen, hints_category)


DATA_NAMES = (("map", "apt_engine_map.json", "which natives nfs.exe registers (made by game_stuff/engine_map.py from nfs.exe)"),
              ("screens", "apt_screen_names.json", "screen id -> movie name, beside the map (made by the same tool; GetScreenName)"),
              ("lang", "English_*.bin", "text of the strings the natives hand to the screens (hints and tips ...)"),
              ("attrib", "undercover_global_dump.json", "attrib data (UndercoverVLT_Dumper output of the 4 vault files)"),
              ("names", "hashes_main.txt", "names for the attrib hashes (classes, fields, collections)"),
              ("exe", "nfs.exe", "only to remake apt_engine_map.json (game_stuff/engine_map.py), not needed to run the viewer"))


def find_data(data_dir=None):
    """Where the engine data is: {role: path or None}. The folder is Apt/engine_data (or data_dir); the engine map is also looked for in Apt/game_stuff."""
    here = os.path.dirname(os.path.abspath(__file__))
    d = data_dir or os.path.join(here, "engine_data")
    names = {n.lower(): n for n in os.listdir(d)} if os.path.isdir(d) else {}

    def one(*wanted):
        for w in wanted:
            if w.lower() in names:
                return os.path.join(d, names[w.lower()])
        return None
    out = {"dir": d, "map": one("apt_engine_map.json") or (os.path.join(here, "game_stuff", "apt_engine_map.json")
                                                          if os.path.exists(os.path.join(here, "game_stuff", "apt_engine_map.json")) else None),
           "attrib": one("undercover_global_dump.json") or next((os.path.join(d, n) for n in names.values() if "dump" in n.lower() and n.lower().endswith(".json")), None),
           "names": one("hashes_main.txt") or next((os.path.join(d, n) for n in names.values() if n.lower().startswith("hashes") and n.lower().endswith(".txt")), None),
           "exe": one("nfs.exe"),
           "screens": None,
           "lang": d if any(n.lower().startswith("english_") and n.lower().endswith(".bin") for n in names.values()) else None}
    if out["map"]:                                              # the screen table lives next to the map
        sib = os.path.join(os.path.dirname(out["map"]), "apt_screen_names.json")
        out["screens"] = sib if os.path.exists(sib) else None
    return out


def status(paths):
    """[(role, found, text)] for the check tool and the viewer's start message."""
    rows = []
    for role, name, why in DATA_NAMES:
        p = paths.get(role)
        detail = ""
        if p and role == "lang":
            detail = "%d strings" % len(apt_data.Language(p).table)
        elif p and role == "screens":
            detail = "%d screens" % len(json.load(open(p)))
        elif p and role == "map":
            detail = "%d objects with natives" % len(json.load(open(p))["objects"])
        elif p and role == "attrib":
            detail = "%d classes" % len(json.load(open(p))["classes"])
        elif p and role == "names":
            detail = "%d names" % len(apt_data.load_names(p))
        rows.append((role, bool(p), "%s -> %s%s | %s" % (name, p or "NOT FOUND (put it in %s)" % paths["dir"], " (%s)" % detail if detail else "", why)))
    return rows


def build_default(data_dir=None, widescreen=True, hints_category="hints_career"):
    """An Engine from the data folder, or None without an engine map. Missing data only means those natives answer undefined."""
    paths = find_data(data_dir)
    if not paths["map"]:
        return None
    return build(paths["map"], paths["lang"], paths["attrib"], paths["names"], widescreen, hints_category)

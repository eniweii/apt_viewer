"""
The UI sounds of the game: a sound name of a script ("SOUND_UP") -> what is heard, from SOUND/SPLICER/splicer_frontend_common.bnk.

The way nfs.exe does it (CmdAudio.PlaySound, 0x80E220):
  1. the name is hashed (bStringHash) and looked up in the sound set of the screen on top (attrib frontend_sfx; Engine.sound_trigger), which gives a
     trigger number;
  2. the trigger is the entry of the bank (0x489CA0 caps it at 127); a sound that is still playing is stopped first;
  3. an entry is a small mix: 1 to 12 layers, each a sample with its own volume, pitch, start time, pan, length and fades.
Which bank it is, is named in the vault (SpliceBank_FrontEndCommon).

Bank, little endian (container and sample codec as in the bnk extractor written for these files):
  u32 version 1 | u32 size of the records | u32 entries
  entries * 24 bytes: u32 0 | u16 id, u8 0, u8 layers | f32 volume | f32 * 3
  layers * 44 bytes:  u8 sample, u8, u8, u8 flag | f32 volume, pitch, start s, pan degrees, length s, fade in s, fade out s, 1.0, 0.0 | 4 bytes
  u32 samples | samples * u32 offset (from the end of this table)
  sample: big endian u8, u8, u16 rate, u32 count, u32 size, u32 count, then EA-XAS v1 mono blocks (76 bytes = 128 samples)
Read in the exe: volume, pitch, start, pan (0x473C60, 0x481E40). ASSUMED: which of the two short times is the fade in, that fades are linear, and
the pan law (equal power, -90 left, 90 right).
"""
import atexit
import io
import os
import shutil
import struct
import tempfile
import wave

import numpy as np

BANK = "splicer_frontend_common.bnk"
RATE = 48000
LAST_TRIGGER = 127
XA = ((0.0, 0.0), (0.9375, 0.0), (1.796875, -0.8125), (1.53125, -0.859375))
BLOCK = 76


def _s16(v):
    return v - 0x10000 if v & 0x8000 else v


def decode_xas(buf, count=None):
    """EA-XAS v1, mono: a block is 4 groups of 32 samples; a group has two whole samples and a filter in its header, then 30 nibbles."""
    out = []
    for b in range(0, len(buf) - BLOCK + 1, BLOCK):
        for g in range(4):
            h = struct.unpack_from("<I", buf, b + g * 4)[0]
            c1, c2 = XA[h & 15] if h & 15 < 4 else XA[0]
            h2, h1, shift = _s16(h & 0xFFF0), _s16((h >> 16) & 0xFFF0), (h >> 16) & 15
            out += (h2, h1)
            for p in range(b + 16 + g, b + BLOCK, 4):
                for nib in (buf[p] >> 4, buf[p] & 15):
                    v = int((_s16(nib << 12) >> shift) + h1 * c1 + h2 * c2)
                    v = -32768 if v < -32768 else 32767 if v > 32767 else v
                    out.append(v)
                    h2, h1 = h1, v
    return np.array(out[:count], np.float32) / 32768.0


class Bank:
    def __init__(self, data):
        version, size, entries = struct.unpack_from("<3I", data, 0)
        if version != 1 or 12 + size + 4 > len(data) or 24 * entries > size or (size - 24 * entries) % 44:
            raise ValueError("not a splicer bank")
        self.data, self.decoded = data, {}
        self.entries, at = [], 12 + 24 * entries
        for i in range(entries):
            layers = data[12 + 24 * i + 7]
            volume = struct.unpack_from("<f", data, 12 + 24 * i + 8)[0]
            rows = []
            for k in range(layers):
                f = struct.unpack_from("<7f", data, at + 4)
                rows.append(dict(zip(("volume", "pitch", "start", "pan", "length", "fade_in", "fade_out"), f), sample=data[at]))
                at += 44
            self.entries.append((volume, rows))
        n = struct.unpack_from("<I", data, 12 + size)[0]
        base = 16 + size + 4 * n
        starts = [base + o for o in struct.unpack_from("<%dI" % n, data, 16 + size)]
        self.samples = list(zip(starts, starts[1:] + [len(data)]))

    def sample(self, i):
        """(rate, mono samples -1..1)"""
        if i not in self.decoded:
            a, b = self.samples[i]
            rate, count = struct.unpack_from(">HI", self.data, a + 2)
            self.decoded[i] = (rate, decode_xas(self.data[a + 16:b], count))
        return self.decoded[i]

    def mix(self, trigger):
        """The entry as heard: float array (n, 2) at RATE, or None when the trigger is silent (0) or not in the bank."""
        trigger = min(trigger, LAST_TRIGGER)
        if not 0 < trigger < len(self.entries):
            return None
        volume, layers = self.entries[trigger]
        layers = [r for r in layers if r["sample"] < len(self.samples)]
        if not layers:
            return None
        out = np.zeros((int(max(r["start"] + r["length"] for r in layers) * RATE) + 1, 2), np.float32)
        for r in layers:
            rate, s = self.sample(r["sample"])
            step = rate * r["pitch"] / RATE
            n = min(int(r["length"] * RATE), int(len(s) / step))
            if n <= 0:
                continue
            a = np.interp(np.arange(n) * step, np.arange(len(s)), s) * r["volume"]
            t = np.arange(n) / RATE
            if r["fade_in"] > 0:
                a *= np.minimum(t / r["fade_in"], 1.0)
            if r["fade_out"] > 0:
                a *= np.clip((r["length"] - t) / r["fade_out"], 0.0, 1.0)
            angle = np.radians(np.clip(r["pan"], -90.0, 90.0) / 2.0 + 45.0)
            at = int(r["start"] * RATE)
            m = min(n, len(out) - at)
            out[at:at + m, 0] += a[:m] * np.cos(angle)
            out[at:at + m, 1] += a[:m] * np.sin(angle)
        return out * volume


def wav(mix, gain=1.0):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(mix * gain, -1.0, 1.0) * 32767).astype("<i2").tobytes())
    return b.getvalue()


def find_bank(*folders):
    """The bank of a game folder: beside the UI folder (SOUND/SPLICER), or put into the engine data folder. None when it is nowhere."""
    for d in folders:
        for p in (os.path.join(d, BANK), os.path.join(d, "SOUND", "SPLICER", BANK), os.path.join(d, "..", "SOUND", "SPLICER", BANK)) if d else ():
            if os.path.exists(p):
                return os.path.abspath(p)
    return None


class Player:
    """Plays triggers, one at a time like the game. Windows only (winsound, which is part of Python); elsewhere it stays silent."""

    def __init__(self, path, gain=1.0):
        self.bank, self.gain, self.files, self.dir = Bank(open(path, "rb").read()), gain, {}, None
        try:
            import winsound
            self.out = winsound
        except ImportError:
            self.out = None

    def file(self, trigger):
        if trigger not in self.files:
            mix = self.bank.mix(trigger)
            if mix is not None:
                if self.dir is None:
                    self.dir = tempfile.mkdtemp(prefix="apt_sound_")
                    atexit.register(self.close)
                with open(os.path.join(self.dir, "%d.wav" % trigger), "wb") as f:
                    f.write(wav(mix, self.gain))
            self.files[trigger] = os.path.join(self.dir, "%d.wav" % trigger) if mix is not None else None
        return self.files[trigger]

    def play(self, trigger):
        f = self.file(trigger) if self.out else None
        if f:
            try:
                self.out.PlaySound(f, self.out.SND_FILENAME | self.out.SND_ASYNC | self.out.SND_NODEFAULT)
            except RuntimeError:                                # no sound device
                self.out = None

    def close(self):
        if self.out:
            self.out.PlaySound(None, 0)                         # lets go of the file
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir = None

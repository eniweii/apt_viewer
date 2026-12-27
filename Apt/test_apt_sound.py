#!/usr/bin/env python3
"""Checks of the UI sounds (apt_sound.py): a small bank made here, and the game's own when APT_UI points to the UI folder of the game."""
import io
import os
import struct
import sys
import tempfile
import wave

import numpy as np

import apt_sound as S

ok = True


def check(name, cond):
    global ok
    ok = ok and bool(cond)
    print(("PASS " if cond else "FAIL ") + name)


def block(first, second, shift, nibble):
    """One XAS block whose 4 groups are alike, filter 0: the header's two samples, then 30 times the same nibble."""
    head = struct.pack("<I", (first & 0xFFF0) | ((second & 0xFFF0) << 16) | shift << 16)
    return head * 4 + bytes([nibble << 4 | nibble]) * 60


def bank(layers, samples, volume=1.0):
    """Entry 0 is empty, entry 1 has the layers (sample, volume, pitch, start, pan, length, fade in, fade out)."""
    rec = struct.pack("<IHBB4f", 0, 0, 0, 0, 1, 0, 1, 0) + struct.pack("<IHBB4f", 0, 1, 0, len(layers), volume, 0, 1, 0)
    for la in layers:
        rec += struct.pack("<4B9f4x", la[0], 0, 0, 0, *la[1:], 1.0, 0.0)
    body = [struct.pack(">BBHIII", 4, 0, 48000, len(b) // 76 * 128, len(b), len(b) // 76 * 128) + b for b in samples]
    offs = [sum(map(len, body[:i])) for i in range(len(body))]
    return struct.pack("<3I", 1, len(rec), 2) + rec + struct.pack("<%dI" % (1 + len(body)), len(body), *offs) + b"".join(body)


pcm = S.decode_xas(block(0x1000, 0x2000, 2, 1)) * 32768
check("a block is 4 groups of 32 samples: two whole ones, then 30 nibbles shifted down", len(pcm) == 128 and list(pcm[:4]) == [0x1000, 0x2000, 0x400, 0x400])
check("the sample count cuts the last block", len(S.decode_xas(block(0, 0, 0, 0), 100)) == 100)

tone = block(0x4000, 0x4000, 0, 4) * 10                        # 1280 samples at a constant 0.5
n = 1280 / 48000
b = S.Bank(bank([(0, 1.0, 1.0, 0.0, -90.0, n, 0, 0)], [tone]))
m = b.mix(1)
check("a sound panned to -90 is only on the left", abs(m[500, 0] - 0.5) < 1e-3 and abs(m[500, 1]) < 1e-6)
m = S.Bank(bank([(0, 1.0, 1.0, 0.0, 0.0, n, 0, 0), (0, 0.5, 1.0, 0.1, 0.0, n, 0, 0)], [tone], 0.5)).mix(1)
half = 0.5 * 0.5 * np.sqrt(0.5)
check("a second layer starts later and has its own volume; the entry's volume is over both", abs(m[500, 0] - half) < 1e-3 and m[2000, 0] == 0 and abs(m[4800 + 500, 0] - half / 2) < 1e-3)
m = S.Bank(bank([(0, 1.0, 2.0, 0.0, 0.0, n, 0, 0)], [tone])).mix(1)
check("twice the pitch is half as long", m[600, 0] != 0 and m[700, 0] == 0)
m = S.Bank(bank([(0, 1.0, 1.0, 0.0, -90.0, n, n / 2, 0)], [tone])).mix(1)
check("the fade in rises", 0 < m[100, 0] < m[300, 0] < m[640, 0])
check("trigger 0 and one outside the bank are silent", b.mix(0) is None and S.Bank(bank([], [tone])).mix(1) is None and b.mix(5) is None)
try:
    S.Bank(b"\x02" + bytes(40))
    check("another file is refused", False)
except ValueError:
    check("another file is refused", True)
with wave.open(io.BytesIO(S.wav(np.full((10, 2), 2.0)))) as w:
    check("the wav is 16 bit stereo and too loud is cut, not wrapped", w.getnchannels() == 2 and struct.unpack("<h", w.readframes(1)[:2])[0] == 32767)

with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, S.BANK)
    open(path, "wb").write(bank([(0, 1.0, 1.0, 0.0, 0.0, n, 0, 0)], [tone]))
    check("the bank is found in a data folder", S.find_bank(None, d) == os.path.abspath(path) and S.find_bank(os.path.join(d, "none")) is None)
    p = S.Player(path)
    played = []
    p.out = type("Out", (), {"SND_FILENAME": 1, "SND_ASYNC": 2, "SND_NODEFAULT": 4, "PlaySound": staticmethod(lambda f, flags: played.append(f))})
    p.play(1), p.play(1), p.play(0)
    check("a trigger is made once and played each time, a silent one is not", len(played) == 2 and played[0] == played[1] and os.path.exists(played[0]))
    p.close()
    check("closing removes the files", not os.path.exists(played[0]))

game = S.find_bank(os.environ.get("APT_UI", ""))
if game:
    g = S.Bank(open(game, "rb").read())
    check("the game's bank: 128 entries, 56 samples, every layer inside", len(g.entries) == 128 and len(g.samples) == 56 and all(r["sample"] < 56 for _v, rows in g.entries for r in rows))
    up, accept = g.mix(115), g.mix(67)
    check("up and accept are short and not silent", all(0.05 < len(x) / S.RATE < 0.5 and abs(x).max() > 0.02 for x in (up, accept)))
else:
    print("SKIP the game's bank: set APT_UI to the UI folder of the game")

sys.exit(0 if ok else 1)

"""Krátke tiché zvuky, vypočítané pri štarte (žiadne zvukové súbory)."""
from __future__ import annotations

import io
import math
import struct
import threading
import wave
import winsound

RATE = 44100
VOLUME = 0.16

# udalosť → tóny (frekvencia Hz, začiatok s, dĺžka s)
NOTES = {
    "connect": ((392, 0.00, 0.10), (587, 0.07, 0.22)),        # diely zapadnú: nahor
    "disconnect": ((587, 0.00, 0.10), (392, 0.07, 0.20)),     # rozpojenie: nadol
    "join": ((784, 0.00, 0.16),),
    "done": ((659, 0.00, 0.12), (880, 0.09, 0.24)),
    "pair": ((587, 0.00, 0.12), (784, 0.11, 0.12), (587, 0.22, 0.24)),
    "network": ((523, 0.00, 0.14), (523, 0.18, 0.18)),
}


def _render(notes) -> bytes:
    total = int(RATE * (max(s + d for _, s, d in notes) + 0.02))
    buf = [0.0] * total
    for freq, start, length in notes:
        n, first = int(length * RATE), int(start * RATE)
        for i in range(n):
            t = i / RATE
            env = min(1.0, t / 0.006) * (1 - i / n) ** 2      # mäkký nábeh, plynulé doznenie
            buf[first + i] += env * (math.sin(math.tau * freq * t) + 0.25 * math.sin(math.tau * 2 * freq * t))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, v * VOLUME)) * 32767)) for v in buf))
    return out.getvalue()


_cache: dict[str, bytes] = {}
_playing = threading.Lock()


def play(name: str) -> None:
    def run():
        if not _playing.acquire(blocking=False):      # radšej vynechať než zvuky ukladať do radu
            return
        try:
            if name not in _cache:
                _cache[name] = _render(NOTES[name])
            winsound.PlaySound(_cache[name], winsound.SND_MEMORY | winsound.SND_NODEFAULT)
        except RuntimeError:                          # žiadne zvukové zariadenie
            pass
        finally:
            _playing.release()
    threading.Thread(target=run, daemon=True, name="sound").start()

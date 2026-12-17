"""Découpage du flux audio en morceaux à transcrire (logique pure, testable).

On coupe de préférence sur une pause (fin de phrase) dès qu'on a au moins
`min_chunk_s` de parole ; sans pause, on force la coupe à `max_chunk_s` sur le
moment le plus silencieux de la fin du tampon, pour ne pas couper un mot.
Si la transcription prend du retard (CPU de secours…), les morceaux grossissent
automatiquement pour rattraper le direct.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

import numpy as np

SR = 16000
FRAME = 480  # 30 ms


@dataclass
class Chunk:
    start_s: float
    audio: np.ndarray  # float32
    has_speech: bool

    @property
    def end_s(self) -> float:
        return self.start_s + len(self.audio) / SR


class Chunker:
    def __init__(self, min_chunk_s: float = 1.5, max_chunk_s: float = 4.0, pause_s: float = 0.4, start_offset_s: float = 0.0):
        self.min_chunk = int(min_chunk_s * SR)
        self.max_chunk = int(max_chunk_s * SR)
        self.pause_frames = max(1, int(pause_s * SR / FRAME))
        self.buf = np.zeros(0, np.float32)
        self.offset = int(start_offset_s * SR)  # position absolue du début de buf
        self.noise_floor = 0.003
        self.backlog_s = 0.0  # mis à jour par l'appelant (audio en attente)

    def feed(self, pcm16: np.ndarray) -> None:
        self.buf = np.concatenate([self.buf, pcm16.astype(np.float32) / 32768.0])

    def _frame_rms(self, x: np.ndarray) -> np.ndarray:
        n = len(x) // FRAME
        if n == 0:
            return np.zeros(0)
        f = x[: n * FRAME].reshape(n, FRAME)
        return np.sqrt(np.mean(f.astype(np.float64) ** 2, axis=1))

    def _threshold(self, rms: np.ndarray) -> float:
        if len(rms):
            # plancher de bruit : 10e percentile, lissé
            p10 = float(np.percentile(rms, 10))
            self.noise_floor = 0.9 * self.noise_floor + 0.1 * p10 if p10 > 0 else self.noise_floor
        return max(self.noise_floor * 2.5, 0.002)

    def _effective_max(self, n: int) -> int:
        # en retard : on transcrit tout le tampon d'un coup (max 25 s) pour rattraper
        if self.backlog_s > 6:
            return max(self.max_chunk, min(n, 25 * SR))
        return self.max_chunk

    def _cut(self, n: int, thr: float) -> Chunk:
        audio = self.buf[:n]
        rms = self._frame_rms(audio)
        # seuil plus bas que pour la découpe : une voix faible (haut-parleur) compte comme parole
        has_speech = bool(np.sum(rms > max(thr * 0.7, 0.0015)) >= 3)
        c = Chunk(self.offset / SR, audio.copy(), has_speech)
        self.buf = self.buf[n:]
        self.offset += n
        return c

    def next_chunk(self) -> Optional[Chunk]:
        n = len(self.buf)
        if n < self.min_chunk:
            return None
        rms = self._frame_rms(self.buf)
        thr = self._threshold(rms)
        quiet = rms < thr
        maxn = self._effective_max(n)
        # 1) pause assez longue après min_chunk : la première (latence minimale),
        #    ou la dernière si on est en retard (moins d'appels au modèle)
        behind = self.backlog_s > 6
        start_f = self.min_chunk // FRAME
        run = 0
        last_cut = None
        limit_f = min(len(quiet), maxn // FRAME)
        for i in range(start_f, limit_f):
            if quiet[i]:
                run += 1
                if run >= self.pause_frames:
                    mid = i - run // 2
                    if not behind:
                        return self._cut(mid * FRAME, thr)
                    last_cut = mid
            else:
                run = 0
        if last_cut is not None:
            return self._cut(last_cut * FRAME, thr)
        # 2) que du silence : on jette vite pour ne pas accumuler
        if not np.any(~quiet) and n >= self.min_chunk:
            return self._cut(n, thr)
        # 3) coupe forcée au point le plus calme du dernier tiers
        if n >= maxn:
            lo = int(maxn * 0.6) // FRAME
            hi = maxn // FRAME
            seg = rms[lo:hi]
            best = lo + int(np.argmin(seg)) if len(seg) else hi
            return self._cut(max(best, 1) * FRAME, thr)
        return None

    def flush(self) -> Optional[Chunk]:
        if len(self.buf) == 0:
            return None
        rms = self._frame_rms(self.buf)
        return self._cut(len(self.buf), self._threshold(rms))


# Phrases que Whisper « hallucine » sur du silence ou du bruit (corpus sous-titres).
_HALLU = [
    r"sous-?titr", r"amara\.org", r"merci d'avoir regard", r"abonnez-vous",
    r"n'oubliez pas de vous abonner", r"st' ?501", r"radio-canada", r"\bmerci\.?$",
]
_HALLU_RE = re.compile("|".join(_HALLU), re.IGNORECASE)


def is_hallucination(text: str, chunk_s: float = 0.0) -> bool:
    t = text.strip()
    if not t:
        return True
    if _HALLU_RE.search(t):
        # « merci » seul n'est filtré que sur un morceau quasi muet
        if re.fullmatch(r"\W*merci\W*", t, re.IGNORECASE):
            return chunk_s < 1.0
        return True
    # répétitions en boucle (« et et et et et… »)
    words = t.lower().split()
    if len(words) >= 8 and len(set(words)) <= 2:
        return True
    return False


def fmt_ts(s: float) -> str:
    s = int(s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"

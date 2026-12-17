"""Capture micro + écriture WAV résistante aux plantages.

Principe « zéro perte » :
- le callback audio ne fait qu'une copie dans une file (rien de lent) ;
- un thread dédié écrit chaque bloc sur disque et met à jour l'en-tête WAV
  à chaque bloc, avec fsync régulier : si l'app, Whisper ou le PC plante,
  le fichier reste lisible jusqu'aux dernières ~2 secondes ;
- la transcription reçoit une copie des blocs, mais son état n'a aucun effet
  sur l'écriture du fichier.
"""
from __future__ import annotations

import os
import queue
import struct
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import numpy as np

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPWIDTH = 2  # int16
HEADER_SIZE = 44


def _wav_header(data_bytes: int) -> bytes:
    byte_rate = SAMPLE_RATE * CHANNELS * SAMPWIDTH
    return b"".join(
        [
            b"RIFF",
            struct.pack("<I", 36 + data_bytes),
            b"WAVE",
            b"fmt ",
            struct.pack("<IHHIIHH", 16, 1, CHANNELS, SAMPLE_RATE, byte_rate, CHANNELS * SAMPWIDTH, 16),
            b"data",
            struct.pack("<I", data_bytes),
        ]
    )


class CrashSafeWavWriter:
    """WAV 16 kHz mono int16 dont l'en-tête est toujours à jour."""

    def __init__(self, path: Path, fsync_every_s: float = 2.0):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._f = open(self.path, "wb")
        self._f.write(_wav_header(0))
        self.data_bytes = 0
        self._fsync_every = fsync_every_s
        self._last_sync = time.monotonic()

    def write(self, pcm16: np.ndarray) -> None:
        b = pcm16.astype("<i2", copy=False).tobytes()
        f = self._f
        f.write(b)
        self.data_bytes += len(b)
        end = f.tell()
        f.seek(4)
        f.write(struct.pack("<I", 36 + self.data_bytes))
        f.seek(40)
        f.write(struct.pack("<I", self.data_bytes))
        f.seek(end)
        now = time.monotonic()
        if now - self._last_sync >= self._fsync_every:
            f.flush()
            os.fsync(f.fileno())
            self._last_sync = now

    @property
    def duration_s(self) -> float:
        return self.data_bytes / (SAMPLE_RATE * SAMPWIDTH)

    def close(self) -> None:
        if self._f.closed:
            return
        self._f.flush()
        os.fsync(self._f.fileno())
        self._f.close()


def repair_wav(path: Path) -> float:
    """Recalcule l'en-tête d'un WAV interrompu (plantage). Renvoie la durée en s."""
    path = Path(path)
    size = path.stat().st_size
    data = max(0, size - HEADER_SIZE)
    data -= data % SAMPWIDTH
    with open(path, "r+b") as f:
        f.seek(0)
        f.write(_wav_header(data))
    return data / (SAMPLE_RATE * SAMPWIDTH)


def read_wav_float32(path: Path) -> np.ndarray:
    """Lit un WAV 16 kHz mono int16 écrit par cette app → float32 [-1, 1]."""
    raw = Path(path).read_bytes()[HEADER_SIZE:]
    raw = raw[: len(raw) - len(raw) % 2]
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def list_input_devices() -> list[str]:
    import sounddevice as sd

    names = []
    try:
        hostapis = sd.query_hostapis()
        for d in sd.query_devices():
            if d["max_input_channels"] > 0:
                api = hostapis[d["hostapi"]]["name"]
                names.append(f"{d['name']} [{api}]")
    except Exception:
        pass
    return names


def _find_device(name: str):
    import sounddevice as sd

    if not name:
        return None
    hostapis = sd.query_hostapis()
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            label = f"{d['name']} [{hostapis[d['hostapi']]['name']}]"
            if label == name:
                return i
    return None  # micro introuvable → défaut


class AudioRecorder:
    """Enregistre le micro dans un WAV et diffuse les blocs aux abonnés.

    on_block(pcm16) est appelé depuis le thread d'écriture (jamais depuis le
    callback audio). Les exceptions des abonnés sont avalées : elles ne doivent
    jamais interrompre l'écriture du fichier.
    """

    def __init__(self, wav_path: Path, device_name: str = "", on_block: Optional[Callable[[np.ndarray], None]] = None):
        self.wav_path = Path(wav_path)
        self.device_name = device_name
        self.on_block = on_block
        self._q: "queue.Queue[Optional[np.ndarray]]" = queue.Queue()
        self._writer: Optional[CrashSafeWavWriter] = None
        self._thread: Optional[threading.Thread] = None
        self._stream = None
        self._resampler = None
        self.level_db = -90.0
        self.overflows = 0
        self.error: Optional[str] = None
        self.native_rate = SAMPLE_RATE

    # -- callback audio : aussi court que possible
    def _callback(self, indata, frames, time_info, status):
        if status and status.input_overflow:
            self.overflows += 1
        self._q.put(indata[:, 0].copy())

    def start(self) -> None:
        import sounddevice as sd

        self._writer = CrashSafeWavWriter(self.wav_path)
        dev = _find_device(self.device_name)
        try:
            self._stream = sd.InputStream(
                device=dev, samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                blocksize=1600, callback=self._callback,
            )
        except Exception:
            # Le micro ne sait pas faire 16 kHz : on capture à sa fréquence
            # native et on rééchantillonne (soxr, en flux, sans clics).
            import soxr

            info = sd.query_devices(dev if dev is not None else sd.default.device[0], "input")
            self.native_rate = int(info["default_samplerate"])
            self._resampler = soxr.ResampleStream(self.native_rate, SAMPLE_RATE, 1, dtype="float32", quality="HQ")
            self._stream = sd.InputStream(
                device=dev, samplerate=self.native_rate, channels=1, dtype="float32",
                blocksize=int(self.native_rate / 10), callback=self._callback,
            )
        self._thread = threading.Thread(target=self._write_loop, name="wav-writer", daemon=True)
        self._thread.start()
        self._stream.start()

    def _write_loop(self) -> None:
        while True:
            block = self._q.get()
            last = block is None
            if last:
                if self._resampler is None:
                    break
                block = self._resampler.resample_chunk(np.zeros(0, np.float32), last=True)
            elif self._resampler is not None:
                block = self._resampler.resample_chunk(block)
            if block is not None and len(block):
                pcm = np.clip(block * 32768.0, -32768, 32767).astype(np.int16)
                try:
                    self._writer.write(pcm)
                except Exception as e:  # disque plein…
                    self.error = f"Écriture audio impossible : {e}"
                rms = float(np.sqrt(np.mean(block.astype(np.float64) ** 2)) + 1e-9)
                self.level_db = max(-90.0, 20 * np.log10(rms))
                if self.on_block is not None:
                    try:
                        self.on_block(pcm)
                    except Exception:
                        pass
            if last:
                break

    @property
    def duration_s(self) -> float:
        return self._writer.duration_s if self._writer else 0.0

    def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self._q.put(None)
        if self._thread is not None:
            self._thread.join(timeout=10)
        if self._writer is not None:
            self._writer.close()

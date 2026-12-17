"""Processus séparé de transcription en direct (faster-whisper).

Il tourne dans son propre processus : si CUDA ou Whisper plante (y compris un
crash natif), l'application principale et l'enregistrement audio continuent.

Messages reçus (in_q) :
  ("reset", call_id, start_offset_s)   nouvel appel / reprise en cours d'appel
  ("audio", call_id, bytes_pcm16)
  ("flush", call_id)                    fin d'appel : transcrire le reste
  ("quit",)
Messages émis (out_q) :
  ("status", texte)
  ("ready", description)
  ("seg", call_id, start_s, end_s, texte)
  ("flushed", call_id)
  ("fatal", texte)
"""
from __future__ import annotations

import queue
import time
import traceback
import numpy as np


def _load_model(cfg: dict, out_q):
    from faster_whisper import WhisperModel

    attempts = []
    if cfg.get("live_device", "cuda") == "cuda":
        attempts.append((cfg["live_model"], "cuda", cfg.get("live_compute_type", "float16")))
        attempts.append((cfg["live_model"], "cuda", "int8_float16"))
    # secours CPU : modèle plus léger pour rester proche du temps réel
    attempts.append(("small", "cpu", "int8"))
    last_err = None
    for name, device, ctype in attempts:
        try:
            out_q.put(("status", f"Chargement du modèle {name} ({device})…"))
            model = WhisperModel(name, device=device, compute_type=ctype)
            # petit essai pour vérifier que le GPU répond vraiment
            import numpy as np

            segs, _ = model.transcribe(np.zeros(16000, np.float32), language="fr", vad_filter=False, beam_size=1)
            list(segs)
            return model, f"{name} · {device.upper()} · {ctype}"
        except Exception as e:  # noqa: BLE001
            last_err = e
            out_q.put(("status", f"Échec {name}/{device} : {e}"))
    raise RuntimeError(f"Aucun modèle Whisper utilisable : {last_err}")


def boost_quiet(audio: np.ndarray, target_peak: float = 0.7, max_gain: float = 10.0) -> np.ndarray:
    """Remonte le volume d'un morceau trop faible avant Whisper (le WAV n'est pas modifié)."""
    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if peak < 1e-4 or peak >= target_peak / 2:
        return audio
    gain = min(max_gain, target_peak / peak)
    return np.clip(audio * gain, -1.0, 1.0).astype(np.float32)


def run(in_q, out_q, cfg: dict) -> None:
    try:
        from .gpu import add_cuda_dll_dirs

        add_cuda_dll_dirs()
        import numpy as np

        from .streaming import Chunker, is_hallucination

        model, desc = _load_model(cfg, out_q)
        out_q.put(("ready", desc))
    except Exception as e:  # noqa: BLE001
        out_q.put(("fatal", f"{e}\n{traceback.format_exc()}"))
        return

    vocab = (cfg.get("vocabulary") or "").strip()
    max_chunk = float(cfg.get("max_chunk_s", 4.0))
    call_id = None
    chunker = Chunker(max_chunk_s=max_chunk)
    context = ""  # fin du texte déjà transcrit → continuité entre morceaux

    def transcribe(chunk):
        nonlocal context
        if not chunk.has_speech:
            return
        prompt = " ".join(p for p in (vocab, context[-200:]) if p) or None
        segs, _ = model.transcribe(
            boost_quiet(chunk.audio), language="fr", beam_size=5, vad_filter=True,
            # VAD plus tolérant : la voix du prospect au haut-parleur est souvent faible
            vad_parameters={"min_silence_duration_ms": 300, "threshold": 0.35, "speech_pad_ms": 200},
            condition_on_previous_text=False, initial_prompt=prompt, hotwords=vocab or None,
            without_timestamps=True,
        )
        texts = []
        for s in segs:
            if s.no_speech_prob > 0.6 and s.avg_logprob < -1.0:
                continue
            texts.append(s.text.strip())
        text = " ".join(t for t in texts if t).strip()
        dur = len(chunk.audio) / 16000
        if text and not is_hallucination(text, dur):
            context = (context + " " + text)[-400:]
            out_q.put(("seg", call_id, chunk.start_s, chunk.end_s, text))

    pending_flush = None
    while True:
        # on vide tout ce qui est arrivé avant de transcrire (rattrapage du retard)
        msgs = []
        try:
            msgs.append(in_q.get(timeout=0.2))
            while True:
                msgs.append(in_q.get_nowait())
        except queue.Empty:
            pass
        for m in msgs:
            kind = m[0]
            if kind == "quit":
                return
            if kind == "reset":
                call_id = m[1]
                chunker = Chunker(max_chunk_s=max_chunk, start_offset_s=m[2])
                context = ""
            elif kind == "audio":
                if m[1] == call_id:
                    chunker.feed(np.frombuffer(m[2], dtype=np.int16))
            elif kind == "flush":
                pending_flush = m[1]
        try:
            chunker.backlog_s = len(chunker.buf) / 16000
            while True:
                c = chunker.next_chunk()
                if c is None:
                    break
                t0 = time.monotonic()
                transcribe(c)
                # si on a pris du retard, le chunker grossira les morceaux
                chunker.backlog_s = len(chunker.buf) / 16000 + (time.monotonic() - t0)
            if pending_flush is not None and pending_flush == call_id:
                c = chunker.flush()
                if c is not None:
                    transcribe(c)
                out_q.put(("flushed", pending_flush))
                pending_flush = None
            elif pending_flush is not None:
                out_q.put(("flushed", pending_flush))
                pending_flush = None
        except Exception as e:  # noqa: BLE001
            out_q.put(("status", f"Erreur de transcription (morceau ignoré) : {e}"))

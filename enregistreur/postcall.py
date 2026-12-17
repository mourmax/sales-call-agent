"""Traitement après l'appel, dans un processus séparé :
transcription complète de qualité (WhisperX, large-v3) + diarisation pyannote
→ transcript_diarise.md étiqueté « Moi » / « Prospect ».

Identification de l’utilisateur : l'échantillon de voix enregistré dans les réglages est
collé au début de l'audio avant la diarisation ; le locuteur que pyannote
attribue à cet échantillon est l’utilisateur. Pas besoin de comparer des empreintes
vocales issues de modèles différents. Sans échantillon : le locuteur le plus
fort au micro (l’utilisateur, à côté du PC ; le prospect sort du haut-parleur) est l’utilisateur.

Usage : python -m enregistreur --postcall <dossier_appel>
"""
from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path

import numpy as np

from .audio import SAMPLE_RATE, read_wav_float32, repair_wav
from .config import load_config, voice_sample_path
from .streaming import fmt_ts

GAP_S = 1.0  # silence entre l'échantillon de voix et l'appel


def log(msg: str) -> None:
    print(f"PROGRESS {msg}", flush=True)


def _device():
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", "int8"


def _free_gpu():
    import gc

    gc.collect()
    try:
        import torch

        torch.cuda.empty_cache()
    except Exception:
        pass


def transcribe_whisperx(audio, cfg, device, ctype):
    import whisperx

    v = cfg.vocabulary.strip()
    log(f"Transcription complète ({cfg.post_model}, {device})…")
    try:
        asr_options = {"initial_prompt": v, "hotwords": v} if v else None
        model = whisperx.load_model(cfg.post_model, device, compute_type=ctype, language="fr", asr_options=asr_options)
    except TypeError:  # version de WhisperX sans « hotwords »
        asr_options = {"initial_prompt": v} if v else None
        model = whisperx.load_model(cfg.post_model, device, compute_type=ctype, language="fr", asr_options=asr_options)
    result = model.transcribe(audio, batch_size=16 if device == "cuda" else 4, language="fr")
    del model
    _free_gpu()
    try:
        log("Alignement des mots…")
        model_a, meta = whisperx.load_align_model(language_code="fr", device=device)
        result = whisperx.align(result["segments"], model_a, meta, audio, device, return_char_alignments=False)
        del model_a
        _free_gpu()
    except Exception as e:  # noqa: BLE001
        log(f"Alignement ignoré : {e}")
    return result


def transcribe_faster_whisper(audio, cfg, device, ctype):
    from faster_whisper import WhisperModel

    log(f"Transcription complète ({cfg.post_model}, {device}, sans WhisperX)…")
    model = WhisperModel(cfg.post_model, device=device, compute_type=ctype)
    segs, _ = model.transcribe(audio, language="fr", vad_filter=True, initial_prompt=cfg.vocabulary or None,
                                hotwords=cfg.vocabulary or None)
    return {"segments": [{"start": s.start, "end": s.end, "text": s.text.strip()} for s in segs]}


def diarize(audio, cfg, device):
    """Renvoie (DataFrame des tours de parole sur la timeline de l'appel, label de l’utilisateur)."""
    from whisperx.diarize import DiarizationPipeline

    sample_p = voice_sample_path()
    offset = 0.0
    sample_span = None
    full = audio
    if sample_p.exists():
        sample = read_wav_float32(sample_p)
        if len(sample) > SAMPLE_RATE * 3:
            gap = np.zeros(int(GAP_S * SAMPLE_RATE), np.float32)
            full = np.concatenate([sample, gap, audio])
            offset = (len(sample) + len(gap)) / SAMPLE_RATE
            sample_span = (0.0, len(sample) / SAMPLE_RATE)
    log("Diarisation (qui parle quand)…")
    try:
        pipe = DiarizationPipeline(token=cfg.hf_token, device=device)
    except TypeError:  # anciennes versions de WhisperX
        pipe = DiarizationPipeline(use_auth_token=cfg.hf_token, device=device)
    df = pipe(full, num_speakers=2)

    ju_label = None
    if sample_span is not None:
        overlap = {}
        for _, r in df.iterrows():
            o = max(0.0, min(r["end"], sample_span[1]) - max(r["start"], sample_span[0]))
            overlap[r["speaker"]] = overlap.get(r["speaker"], 0.0) + o
        if overlap and max(overlap.values()) > 1.0:
            ju_label = max(overlap, key=overlap.get)

    # retour sur la timeline de l'appel
    df = df.copy()
    df["start"] = df["start"] - offset
    df["end"] = df["end"] - offset
    df = df[df["end"] > 0].copy()
    df.loc[df["start"] < 0, "start"] = 0.0

    if ju_label is None:  # repli : le plus fort au micro
        energy = {}
        for _, r in df.iterrows():
            a, b = int(r["start"] * SAMPLE_RATE), int(r["end"] * SAMPLE_RATE)
            seg = audio[a:b]
            if len(seg):
                e = float(np.sqrt(np.mean(seg.astype(np.float64) ** 2)))
                tot, dur = energy.get(r["speaker"], (0.0, 0.0))
                energy[r["speaker"]] = (tot + e * len(seg), dur + len(seg))
        if energy:
            ju_label = max(energy, key=lambda k: energy[k][0] / max(energy[k][1], 1))
    return df, ju_label, sample_span is not None


def build_markdown(segments, names: dict, me: str, note: str = "") -> str:
    lines = []
    if note:
        lines.append(f"> {note}\n")
    cur, buf, t0 = None, [], 0.0
    for s in segments:
        spk = names.get(s.get("speaker"), "?") if names else None
        text = (s.get("text") or "").strip()
        if not text:
            continue
        if spk != cur and buf:
            lines.append(f"**{cur}** [{fmt_ts(t0)}] : {' '.join(buf)}" if cur else f"[{fmt_ts(t0)}] {' '.join(buf)}")
            buf = []
        if not buf:
            t0 = s.get("start", 0.0)
        cur = spk
        buf.append(text)
    if buf:
        lines.append(f"**{cur}** [{fmt_ts(t0)}] : {' '.join(buf)}" if cur else f"[{fmt_ts(t0)}] {' '.join(buf)}")
    return "\n\n".join(lines) + "\n"


def main(call_dir: str) -> int:
    d = Path(call_dir)
    wav = d / "audio.wav"
    status = {"ok": False, "diarized": False, "ju_from_sample": False, "error": None, "started": time.time()}
    cfg = load_config()
    try:
        from .gpu import add_cuda_dll_dirs

        add_cuda_dll_dirs()
        dur = repair_wav(wav)
        log(f"Audio : {fmt_ts(dur)}")
        audio = read_wav_float32(wav)
        device, ctype = _device()

        try:
            result = transcribe_whisperx(audio, cfg, device, ctype)
            have_wx = True
        except ImportError:
            have_wx = False
            result = transcribe_faster_whisper(audio, cfg, device, ctype)
        except Exception as e:  # noqa: BLE001
            log(f"WhisperX a échoué ({e}), repli faster-whisper")
            have_wx = False
            _free_gpu()
            result = transcribe_faster_whisper(audio, cfg, device, ctype)

        note = ""
        names = {}
        if have_wx and cfg.hf_token.strip():
            try:
                import whisperx

                df, me, from_sample = diarize(audio, cfg, device)
                result = whisperx.assign_word_speakers(df, result)
                labels = sorted({s.get("speaker") for s in result["segments"] if s.get("speaker")})
                other = 1
                for lab in labels:
                    if lab == me:
                        names[lab] = cfg.my_name
                    else:
                        names[lab] = "Prospect" if other == 1 else f"Interlocuteur {other + 1}"
                        other += 1
                status["diarized"] = True
                status["ju_from_sample"] = from_sample
                if not from_sample:
                    note = (f"Identification de {cfg.my_name} estimée par le volume au micro "
                            "(enregistre ton échantillon de voix dans les Réglages pour fiabiliser).")
            except Exception as e:  # noqa: BLE001
                note = f"Diarisation indisponible : {e}"
                log(note)
        elif not cfg.hf_token.strip():
            note = "Diarisation désactivée : jeton Hugging Face absent (Réglages)."
        else:
            note = "Diarisation indisponible : WhisperX non installé."

        md = build_markdown(result["segments"], names, cfg.my_name, note)
        (d / "transcript_diarise.md").write_text(md, encoding="utf-8")
        (d / "transcript_postcall.json").write_text(
            json.dumps([{k: s.get(k) for k in ("start", "end", "text", "speaker")} for s in result["segments"]],
                       ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
        status["ok"] = True
        log("Terminé")
    except Exception as e:  # noqa: BLE001
        status["error"] = f"{e}"
        (d / "postcall_erreur.txt").write_text(traceback.format_exc(), encoding="utf-8")
        log(f"ERREUR {e}")
    status["finished"] = time.time()
    (d / "postcall.json").write_text(json.dumps(status, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if status["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))

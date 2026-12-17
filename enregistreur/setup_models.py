"""Télécharge les modèles une fois pour toutes (appelé par install.ps1),
pour que le premier appel démarre sans attendre de téléchargement."""
from __future__ import annotations

import sys


def main() -> int:
    from .config import load_config
    from .gpu import add_cuda_dll_dirs

    add_cuda_dll_dirs()
    cfg = load_config()
    from faster_whisper.utils import download_model

    for name in {cfg.live_model, cfg.post_model, "small"}:
        print(f"Téléchargement du modèle Whisper « {name} »…", flush=True)
        download_model(name)
    try:
        import whisperx

        print("Téléchargement du modèle d'alignement français…", flush=True)
        whisperx.load_align_model(language_code="fr", device="cpu")
    except Exception as e:  # noqa: BLE001
        print(f"(alignement : {e})")
    if cfg.hf_token:
        try:
            from whisperx.diarize import DiarizationPipeline

            print("Téléchargement du modèle de diarisation pyannote…", flush=True)
            try:
                DiarizationPipeline(token=cfg.hf_token, device="cpu")
            except TypeError:
                DiarizationPipeline(use_auth_token=cfg.hf_token, device="cpu")
        except Exception as e:  # noqa: BLE001
            print(f"(diarisation : {e})")
    else:
        print("Jeton Hugging Face absent : modèle de diarisation téléchargé au premier appel.")
    print("Modèles prêts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

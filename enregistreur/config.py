"""Configuration locale (JSON dans le profil utilisateur, jamais dans le code)."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_NAME = "EnregistreurAppels"


def app_root() -> Path:
    """Dossier d'installation (là où se trouve le dossier enregistreur/ ou l'exe)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def config_dir() -> Path:
    base = os.environ.get("APPDATA")
    if base:
        d = Path(base) / APP_NAME
    else:
        d = Path.home() / ".config" / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return config_dir() / "config.json"


def voice_sample_path() -> Path:
    p = config_dir() / "echantillon_voix.wav"
    old = config_dir() / "echantillon_voix_ju.wav"  # nom des premières versions
    return old if old.exists() and not p.exists() else p


GENERAL_TRAME = "Générale"

# trames prêtes à l'emploi, ajoutées une seule fois (si l'utilisateur en supprime une, elle ne revient pas).
# Exemple : PRESET_TRAMES = {"Ma cible": "Étape 1\nÉtape 2"} et PRESET_INTROS = {"Ma cible": "Titre | phrase"}
PRESET_TRAMES: dict = {}
PRESET_INTROS: dict = {}


@dataclass
class Config:
    # Claude (récap)
    anthropic_api_key: str = ""
    # Récap en direct (toutes les 45 s) : modèle rapide et économique.
    claude_model_live: str = "claude-haiku-5-5"
    # Compte-rendu final (un seul appel par conversation) : rédaction plus soignée.
    claude_model_final: str = "claude-sonnet-5-5"
    recap_interval_s: int = 45
    # Audio
    input_device: str = ""  # nom du micro ; vide = micro par défaut de Windows
    calls_dir: str = ""  # vide = <dossier de l'app>/appels
    # Transcription en direct (faster-whisper)
    live_model: str = "large-v3-turbo"
    live_device: str = "cuda"  # cuda | cpu
    live_compute_type: str = "float16"
    max_chunk_s: float = 4.0
    # Après l'appel (WhisperX + pyannote)
    post_model: str = "large-v3"
    hf_token: str = ""
    # Vocabulaire métier : noms propres, produits… aide Whisper à bien les écrire
    vocabulary: str = ""
    # Copilote d'appel (suggestions pendant l'appel)
    copilot_enabled: bool = True
    copilot_interval_s: int = 20
    offer_context: str = ""  # pitch, prix, arguments, réponses aux objections
    call_script: str = ""  # ancienne trame unique (reprise dans « trames » au premier lancement)
    # trames d'appel : nom → étapes (une par ligne) ; texte vide = trame générale par défaut
    trames: dict = field(default_factory=lambda: {GENERAL_TRAME: ""})
    trame_active: str = GENERAL_TRAME
    intros: dict = field(default_factory=dict)  # trame → introduction ; absente = celle de la trame générale
    trames_offertes: list = field(default_factory=list)  # trames prêtes à l'emploi déjà proposées
    intro_script: str = ""  # introduction de l'appel, « Titre | phrase » par ligne ; vide = intro par défaut
    # Interface
    theme: str = "systeme"  # systeme | clair | sombre
    recap_font_pt: int = 17
    my_name: str = "Moi"

    def resolved_calls_dir(self) -> Path:
        d = Path(self.calls_dir) if self.calls_dir else app_root() / "appels"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def api_key(self) -> str:
        return self.anthropic_api_key.strip() or os.environ.get("ANTHROPIC_API_KEY", "")


def _migrate(cfg: Config, data: dict) -> None:
    """Anciennes configs : la trame unique devient « Ma trame », à côté de la trame générale."""
    if not isinstance(cfg.trames, dict):
        cfg.trames = {}
    if "trames" not in data and cfg.call_script.strip():
        cfg.trames["Ma trame"] = cfg.call_script.strip()
    cfg.trames.setdefault(GENERAL_TRAME, "")
    if not isinstance(cfg.intros, dict):
        cfg.intros = {}
    if not isinstance(cfg.trames_offertes, list):
        cfg.trames_offertes = []
    for name, text in PRESET_TRAMES.items():
        if name not in cfg.trames_offertes:
            cfg.trames.setdefault(name, text)
            cfg.trames_offertes.append(name)
    for name, text in PRESET_INTROS.items():
        key = f"intro:{name}"
        if key not in cfg.trames_offertes and name in cfg.trames:
            cfg.intros.setdefault(name, text)
            cfg.trames_offertes.append(key)
    if cfg.trame_active not in cfg.trames:
        cfg.trame_active = GENERAL_TRAME


def load_config() -> Config:
    p = config_path()
    cfg = Config()
    data: dict = {}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            known = {f.name for f in fields(Config)}
            for k, v in data.items():
                if k in known:
                    setattr(cfg, k, v)
        except (OSError, ValueError, AttributeError):
            data = {}
    try:
        _migrate(cfg, data if isinstance(data, dict) else {})
    except (AttributeError, TypeError):
        pass
    return cfg


def save_config(cfg: Config) -> None:
    p = config_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(cfg), indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)

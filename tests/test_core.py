import queue
import struct
import threading
import wave
from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pytest

from enregistreur.audio import CrashSafeWavWriter, read_wav_float32, repair_wav
from enregistreur.postcall import build_markdown
from enregistreur.session import create_call_dir, folder_name, rename_call_dir, slugify
from enregistreur.streaming import SR, Chunker, fmt_ts, is_hallucination

rng = np.random.default_rng(0)


def speech(sec, amp=0.2):
    """Bruit modulé ≈ parole (énergie forte)."""
    n = int(sec * SR)
    t = np.arange(n) / SR
    return (rng.standard_normal(n) * amp * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * t))).astype(np.float32)


def silence(sec, amp=0.001):
    return (rng.standard_normal(int(sec * SR)) * amp).astype(np.float32)


def pcm(x):
    return (np.clip(x, -1, 1) * 32767).astype(np.int16)


def test_chunker_cuts_on_pause():
    c = Chunker(min_chunk_s=1.5, max_chunk_s=4.0)
    c.feed(pcm(np.concatenate([speech(2.0), silence(0.8), speech(1.0)])))
    ch = c.next_chunk()
    assert ch is not None and ch.has_speech
    # coupe au milieu de la pause (entre 2.0 et 2.8 s)
    assert 2.0 <= ch.end_s <= 2.8
    assert ch.start_s == 0.0


def test_chunker_forces_cut_without_pause():
    c = Chunker(min_chunk_s=1.5, max_chunk_s=4.0)
    c.feed(pcm(speech(6.0)))
    ch = c.next_chunk()
    assert ch is not None
    assert 2.3 <= ch.end_s - ch.start_s <= 4.0


def test_chunker_waits_when_too_short():
    c = Chunker()
    c.feed(pcm(speech(1.0)))
    assert c.next_chunk() is None


def test_chunker_drops_silence_flagged():
    c = Chunker()
    c.feed(pcm(silence(3.0)))
    ch = c.next_chunk()
    assert ch is not None and not ch.has_speech


def test_chunker_timestamps_are_continuous():
    c = Chunker()
    audio = np.concatenate([speech(2), silence(0.6), speech(3), silence(0.6), speech(5), silence(1)])
    for i in range(0, len(audio), 1600):
        c.feed(pcm(audio[i:i + 1600]))
    chunks = []
    while (ch := c.next_chunk()) is not None:
        chunks.append(ch)
    last = c.flush()
    if last:
        chunks.append(last)
    for a, b in zip(chunks, chunks[1:]):
        assert abs(a.end_s - b.start_s) < 1e-6
    assert abs(chunks[-1].end_s - len(audio) / SR) < 0.01
    assert max(ch.end_s - ch.start_s for ch in chunks) <= 4.0 + 1e-6


def test_chunker_grows_when_behind():
    c = Chunker(max_chunk_s=4.0)
    c.feed(pcm(speech(20)))
    c.backlog_s = 20
    ch = c.next_chunk()
    assert ch.end_s - ch.start_s > 8


def test_hallucinations():
    assert is_hallucination("Sous-titres réalisés par la communauté d'Amara.org")
    assert is_hallucination("Merci d'avoir regardé cette vidéo !")
    assert is_hallucination("   ")
    assert is_hallucination("et et et et et et et et et")
    assert not is_hallucination("Nous sommes 25 salariés sur deux sites.")
    assert not is_hallucination("Merci.", chunk_s=2.5)
    assert is_hallucination("Merci.", chunk_s=0.5)


def test_wav_header_valid_without_close(tmp_path):
    p = tmp_path / "a.wav"
    w = CrashSafeWavWriter(p)
    for _ in range(10):
        w.write(pcm(speech(0.1)))
    w._f.flush()  # plantage simulé : jamais fermé
    with wave.open(str(p)) as r:
        assert r.getframerate() == 16000 and r.getnchannels() == 1
        assert r.getnframes() == 16000
    w.close()


def test_repair_wav(tmp_path):
    p = tmp_path / "b.wav"
    w = CrashSafeWavWriter(p)
    w.write(pcm(speech(1)))
    w.close()
    with open(p, "ab") as f:  # données écrites après la dernière mise à jour d'en-tête
        f.write(pcm(speech(0.5)).tobytes())
    dur = repair_wav(p)
    assert abs(dur - 1.5) < 1e-6
    assert len(read_wav_float32(p)) == 24000


def test_slug_and_folders(tmp_path):
    assert slugify("Boulangerie Éric & Fils") == "boulangerie-eric-fils"
    assert slugify("") == "prospect"
    t = datetime(2026, 12, 17, 9, 5)
    assert folder_name(t, "Café du Port") == "2026-12-17_09h05_cafe-du-port"
    d = create_call_dir(tmp_path, t, "")
    assert d.name == "2026-12-17_09h05_prospect"
    d2 = create_call_dir(tmp_path, t, "")
    assert d2.name.endswith("-2")
    (d / "x.txt").write_text("ok")
    new = rename_call_dir(d, t, "Martin SA")
    assert new.name == "2026-12-17_09h05_martin-sa" and (new / "x.txt").exists()


def test_build_markdown_groups_turns():
    segs = [
        {"start": 0, "text": "Bonjour", "speaker": "S0"},
        {"start": 2, "text": "je vous appelle", "speaker": "S0"},
        {"start": 5, "text": "Oui ?", "speaker": "S1"},
        {"start": 70, "text": "On est 12.", "speaker": "S1"},
    ]
    md = build_markdown(segs, {"S0": "Camille", "S1": "Prospect"}, "Camille")
    assert md.startswith("**Camille** [00:00] : Bonjour je vous appelle")
    assert "**Prospect** [00:05] : Oui ? On est 12." in md
    md2 = build_markdown(segs, {}, "Camille", note="pas de diarisation")
    assert md2.startswith("> pas de diarisation") and "[01:10]" not in md2  # regroupé sans locuteurs


def test_fmt_ts():
    assert fmt_ts(65) == "01:05" and fmt_ts(3725) == "1:02:05"


def test_worker_protocol_with_fake_model(monkeypatch):
    from enregistreur import transcriber_worker as tw

    class FakeModel:
        def transcribe(self, audio, **kw):
            seg = SimpleNamespace(text=f" {len(audio) / SR:.1f}s de parole", no_speech_prob=0.0, avg_logprob=-0.2)
            return [seg], None

    monkeypatch.setattr(tw, "_load_model", lambda cfg, q: (FakeModel(), "fake"))
    in_q, out_q = queue.Queue(), queue.Queue()
    th = threading.Thread(target=tw.run, args=(in_q, out_q, {"max_chunk_s": 4.0}), daemon=True)
    th.start()
    in_q.put(("reset", 7, 0.0))
    audio = np.concatenate([speech(2), silence(0.7), speech(1.2)])
    for i in range(0, len(audio), 1600):
        in_q.put(("audio", 7, pcm(audio[i:i + 1600]).tobytes()))
    in_q.put(("audio", 99, pcm(speech(3)).tobytes()))  # autre appel : ignoré
    in_q.put(("flush", 7))
    msgs = []
    while True:
        m = out_q.get(timeout=10)
        msgs.append(m)
        if m[0] == "flushed":
            break
    in_q.put(("quit",))
    th.join(5)
    segs = [m for m in msgs if m[0] == "seg"]
    assert msgs[0] == ("ready", "fake")
    assert len(segs) == 2 and all(s[1] == 7 for s in segs)
    assert segs[0][2] == 0.0 and abs(segs[1][3] - len(audio) / SR) < 0.01


def test_copilot_merge_keeps_manual_state_and_trame():
    from enregistreur.copilot import Item, merge, trame_items

    items = trame_items("Effectif\nOutil actuel\nPrix")
    assert [i.id for i in items] == ["t1", "t2", "t3"]
    items = merge(items, [
        {"id": "t1", "kind": "trame", "text": "réécrit", "why": "", "priority": 2, "covered": True},
        {"id": "n1", "kind": "question", "text": "Q1", "why": "", "priority": 1, "covered": False},
        {"id": "n2", "kind": "relance", "text": "R1", "why": "", "priority": 3, "covered": False},
        {"id": "zz", "kind": "trame", "text": "étape inventée", "why": "", "priority": 1, "covered": False},
    ], cycle=1)
    ids = [i.id for i in items]
    assert ids[0] == "c1_n1"  # priorité 1 en tête
    assert ids[-1] == "t1"  # traité : en bas
    assert next(i for i in items if i.id == "t1").text == "Effectif"  # la trame garde le texte de l’utilisateur
    assert not any(i.text == "étape inventée" for i in items)
    assert set(ids) >= {"t2", "t3"}
    # L’utilisateur coche Q1 ; le modèle l'oublie et dit t1 non traité : choix manuel et élément coché conservés
    for i in items:
        if i.id == "c1_n1":
            i.manual = True
    items = merge(items, [
        {"id": "t1", "kind": "trame", "text": "x", "why": "", "priority": 2, "covered": False},
        {"id": "n1", "kind": "objection", "text": "Rép", "why": "", "priority": 1, "covered": False},
    ], cycle=2)
    ids = [i.id for i in items]
    assert "c1_n1" in ids and next(i for i in items if i.id == "c1_n1").checked
    assert "c1_n2" not in ids  # suggestion ouverte abandonnée par le modèle : retirée
    assert "c2_n1" in ids and "t2" in ids and "t3" in ids
    assert not next(i for i in items if i.id == "t1").checked


def test_copilot_dismiss_and_bilan():
    import json

    from enregistreur.copilot import Item, bilan_markdown, merge, to_json, _state

    items = [Item("t1", "trame", "Effectif", order=0), Item("c1_n1", "question", "Budget", say="Quel budget ?", order=1),
             Item("c1_n2", "relance", "Hors sujet", order=2)]
    items[2].dismissed = True
    assert "écartée" in _state(items[2])
    # le modèle renvoie la suggestion écartée comme ouverte, puis l'oublie : elle reste écartée
    items = merge(items, [{"id": "c1_n2", "kind": "relance", "text": "Hors sujet", "why": "", "priority": 1,
                           "covered": False}], cycle=2)
    kept = next(i for i in items if i.id == "c1_n2")
    assert kept.dismissed and kept.priority == 2
    items = merge(items, [], cycle=3)
    assert any(i.id == "c1_n2" and i.dismissed for i in items)
    items[0].manual = True
    archive = [Item("t1", "trame", "Effectif", manual=True), Item("c1_n1", "question", "Budget", say="Quel budget ?"),
               Item("c1_n2", "relance", "Hors sujet", dismissed=True)]
    raw = to_json(items, {"nom": "Offre Pro", "raison": "x"}, "decouverte", archive=archive)
    assert [e["bilan"] for e in json.loads(raw)["archive"]] == ["abordee", "non_abordee", "ecartee"]
    md = bilan_markdown(raw)
    assert "Offre Pro" in md and "## Abordées (1)" in md and "## Non abordées (1)" in md and "## Écartées (1)" in md
    assert "« Quel budget ? »" in md
    # ancien format (sans archive) toujours lisible
    old = json.dumps({"offre": {}, "items": [{"id": "t1", "kind": "trame", "text": "Effectif", "checked": True}]})
    assert "## Abordées (1)" in bilan_markdown(old)
    assert bilan_markdown("pas du json") == ""


def test_boost_quiet():
    import numpy as np
    from enregistreur.transcriber_worker import boost_quiet

    quiet = (np.sin(np.linspace(0, 100, 16000)) * 0.05).astype(np.float32)
    out = boost_quiet(quiet)
    assert abs(float(np.max(np.abs(out))) - 0.5) < 0.01  # gain plafonné à 10
    loud = quiet * 10
    assert boost_quiet(loud) is loud


def test_intro_steps_parsing():
    from enregistreur import copilot

    steps = copilot.intro_steps(copilot.DEFAULT_INTRO, "Camille")
    assert len(steps) == 5 and steps[0][0] == "Présentation" and "Bonjour, Camille." in steps[0][1]
    assert "Combien de temps" in steps[2][1] and "30 minutes" not in copilot.DEFAULT_INTRO
    assert copilot.intro_steps("Salut | Ici {moi}.", "Camille") == [("Salut", "Ici Camille.")]
    assert "enregistre" in steps[1][1] and "{moi}" not in "".join(s for _, s in steps)
    assert copilot.intro_steps("- Bonjour !\n\nTitre | Phrase", "Camille") == [("", "Bonjour !"), ("Titre", "Phrase")]


def test_copilot_prompt_stays_neutral():
    """Le copilote ne doit rien supposer du prospect : pas d'exemples sectoriels qui déteignent."""
    from enregistreur import copilot

    low = copilot.SYSTEM.lower()
    for word in ("restau", "planning", "contrôle", "frère"):
        assert word not in low
    assert "uniquement du transcript" in low and "réellement dit" in low


def test_trames_migration_and_choice(tmp_path, monkeypatch):
    import json as _json
    from enregistreur import config, copilot

    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(config, "PRESET_TRAMES", {"Transport": "Taille de la flotte\nPrix"})
    monkeypatch.setattr(config, "PRESET_INTROS", {"Transport": "Présentation | Bonjour, {moi}, spécialiste transport."})
    p = config.config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(_json.dumps({"call_script": "Service du midi\nPrix"}), encoding="utf-8")
    cfg = config.load_config()
    assert cfg.trames["Ma trame"] == "Service du midi\nPrix" and cfg.trames["Générale"] == ""
    assert cfg.trames["Transport"].startswith("Taille de la flotte")
    # une intro par trame ; sans intro propre, c'est celle de la trame générale
    it = copilot.intro_steps(copilot.intro_text(cfg.intros, "Transport", cfg.intro_script), "Camille")
    assert it[0][1] == "Bonjour, Camille, spécialiste transport."
    ig = copilot.intro_steps(copilot.intro_text(cfg.intros, "Ma trame", cfg.intro_script), "Camille")
    assert ig[0][1].startswith("Bonjour, Camille.")
    assert copilot.intro_text({}, "X", "Salut | Ici {moi}") == "Salut | Ici {moi}"
    assert cfg.trame_active == "Générale"  # la trame générale par défaut, l'ancienne reste disponible
    assert copilot.trame_text(cfg.trames, "Générale") == copilot.DEFAULT_TRAME
    assert copilot.trame_text(cfg.trames, "Ma trame").startswith("Service du midi")
    cfg.trame_active = "Ma trame"
    del cfg.trames["Transport"]  # supprimée par l'utilisateur : elle ne revient pas
    config.save_config(cfg)
    again = config.load_config()
    assert again.trame_active == "Ma trame" and "Transport" not in again.trames
    for word in ("restau", "établissement"):
        assert word not in copilot.DEFAULT_TRAME.lower()


def test_public_defaults_are_neutral():
    from enregistreur import config, copilot

    assert config.PRESET_TRAMES == {} and config.PRESET_INTROS == {}
    assert config.Config().my_name == "Moi"
    assert "{moi}" in copilot.DEFAULT_INTRO



import json
"""Test d'intégration de la fenêtre : faux micro, faux Whisper, faux Claude."""
import os
import threading
import time
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


class FakeRecorder:
    def __init__(self, wav_path, device_name="", on_block=None):
        from enregistreur.audio import CrashSafeWavWriter

        self.w = CrashSafeWavWriter(wav_path)
        self.on_block = on_block
        self.level_db, self.overflows, self.error, self.native_rate = -20.0, 0, None, 16000
        self._stop = threading.Event()

    def start(self):
        def loop():
            rng = np.random.default_rng(1)
            while not self._stop.is_set():
                pcm = (rng.standard_normal(1600) * 3000).astype(np.int16)
                self.w.write(pcm)
                if self.on_block:
                    self.on_block(pcm)
                time.sleep(0.005)  # ≈ 20× le temps réel

        self.t = threading.Thread(target=loop, daemon=True)
        self.t.start()

    @property
    def duration_s(self):
        return self.w.duration_s

    def stop(self):
        self._stop.set()
        self.t.join()
        self.w.close()


class FakeTrans:
    def __init__(self, cfg):
        self.ready, self.restarts, self.proc = True, 0, None
        self.in_q = self
        self.out, self.n, self.cid = [], 0, None

    def start(self):
        pass

    def alive(self):
        return True

    def put(self, m):
        self.send(m)

    def send(self, m):
        if m[0] == "reset":
            self.cid = m[1]
        elif m[0] == "audio":
            self.n += 1
            if self.n % 40 == 0:  # une phrase toutes les 4 s d'audio
                t = (self.n - 40) * 0.1
                self.out.append(("seg", self.cid, t, t + 4, f"On est {self.n // 40 * 10} salariés."))
        elif m[0] == "flush":
            self.out.append(("flushed", m[1]))

    def poll(self):
        o, self.out = self.out, []
        return o

    def stop(self):
        pass


def wait(app, cond, timeout=10):
    t0 = time.monotonic()
    while not cond():
        app.processEvents()
        time.sleep(0.02)
        assert time.monotonic() - t0 < timeout, "délai dépassé"


def test_full_call_flow(app, tmp_path, monkeypatch):
    from enregistreur import gui
    from enregistreur.config import load_config, save_config
    from enregistreur.recap import RecapResult

    cfg = load_config()
    cfg.calls_dir = str(tmp_path / "appels")
    cfg.recap_interval_s = 20
    save_config(cfg)

    calls = {"live": 0, "final": []}

    def live(*a, **k):
        calls["live"] += 1
        return RecapResult("## Contexte\n- 12 salariés\n## Besoins et douleurs\n- —")

    def final(api, model, me, prospect, transcript, diarized, vocab="", offers="", missing=""):
        calls["final"].append(diarized)
        calls["missing"] = missing
        return RecapResult("## En bref\nTest.\n## Contexte\n- « On est 10 salariés »")

    monkeypatch.setattr(gui, "AudioRecorder", FakeRecorder)
    monkeypatch.setattr(gui, "TranscriberClient", FakeTrans)
    monkeypatch.setattr(gui.recap_mod, "live_recap", live)
    monkeypatch.setattr(gui.recap_mod, "final_recap", final)

    def suggest(api, model, me, prospect, offer, vocab, items, transcript, current_offer="", phase="", trame_name=""):
        calls.setdefault("cop", []).append(current_offer)
        calls.setdefault("trames", []).append(trame_name)
        calls.setdefault("phases", []).append(phase)
        return {"offre": {"nom": "Offre Pro", "raison": "plannings sur Excel"},
                "progression_decouverte": 85 if len(calls["phases"]) == 1 else 40,
                "manque_decouverte": "budget",
                "items": [{"id": "t1", "kind": "trame", "text": "x", "why": "", "priority": 2, "covered": True},
                          {"id": "n1", "kind": "question", "text": "Combien vous coûte le planning ?",
                           "why": "chiffrer", "priority": 1, "covered": False}]}, None

    monkeypatch.setattr(gui.copilot_mod, "suggest", suggest)
    monkeypatch.setattr(gui.recap_mod, "labels_inverted", lambda *a, **k: True)  # étiquettes inversées détectées
    monkeypatch.setattr(gui.recap_mod, "debrief",
                        lambda *a, **k: RecapResult("## Note de l'appel\n6/10\n## Ce que tu as bien fait\n- ok"))

    def fake_post(self, d):
        (d / "transcript_diarise.md").write_text("**Moi** [00:00] : Bonjour\n\n**Prospect** [00:02] : Oui", encoding="utf-8")
        (d / "postcall.json").write_text('{"ok": true, "diarized": true}', encoding="utf-8")
        self.bus.post_done.emit(str(d), True)

    monkeypatch.setattr(gui.MainWindow, "_start_postcall", fake_post)

    w = gui.MainWindow()
    w.show()
    w.prospect.setText("Garage Dupont")
    w.toggle_record()
    assert w.state == "recording"
    # introduction affichée au début (présentation, accord pour enregistrer), sans « à dire maintenant »
    p = w.copilot_panel
    assert p.intro_active and not p.intro_box.isHidden() and p.hero.isHidden()
    assert "enregistre" in " ".join(say for _, say in p._intro)
    # copilote : trame affichée tout de suite, puis fusion des suggestions
    wait(app, lambda: any(i.id.startswith("c1_") for i in w.copilot_items))
    assert p.hero.isHidden()
    p.intro_btn.click()
    assert not p.intro_active and p.intro_box.isHidden() and not p.hero.isHidden()
    assert not p.intro_link.isHidden()
    p.intro_link.click()
    assert p.intro_active
    p.intro_btn.click()
    wait(app, lambda: not w.copilot_busy)
    assert w.copilot_items[0].text == "Combien vous coûte le planning ?"
    t1 = next(i for i in w.copilot_items if i.id == "t1")
    assert t1.checked and t1.text.startswith("Activité")
    assert calls["trames"][0] == "Générale"
    assert w.copilot_panel.offer.isVisible() and "Offre Pro" in w.copilot_panel.offer.text()
    # jauge : 85 % au premier cycle, ne redescend pas ensuite ; bouton vert dès 80 %
    assert w.copilot_panel.progress.value() == 85 and "85 %" in w.copilot_panel.phase_btn.text()
    # phases : découverte par défaut ; passer à la proposition relance le copilote avec la bonne phase
    assert calls["phases"][-1] == "decouverte"
    n = len(calls["phases"])
    w.copilot_panel.phase_btn.click()
    wait(app, lambda: len(calls["phases"]) > n and not w.copilot_busy)
    assert calls["phases"][-1] == "proposition"
    w._on_copilot_toggled("t1", False)  # l'utilisateur décoche : son choix prime
    assert not next(i for i in w.copilot_items if i.id == "t1").checked
    # croix : l'étape « Prochaine étape datée » est écartée, masquée et marquée dans le bilan
    w._on_copilot_dismissed("t9")
    assert next(i for i in w.copilot_items if i.id == "t9").dismissed
    wait(app, lambda: w.recorder.duration_s > 30)
    w._maybe_live_recap()  # sans attendre 45 s
    wait(app, lambda: calls["live"] == 1 and "12 salariés" in w.recap_view.toMarkdown())
    # changement de trame en cours d'appel : nouvelles étapes, les autres suggestions restent
    w.cfg.trames["Garage"] = "Atelier et nombre de ponts\nPrix"
    w._fill_trame_combo()
    n = len(calls["trames"])
    w.trame_combo.setCurrentText("Garage")
    assert [i.text for i in w.copilot_items if i.kind == "trame"] == ["Atelier et nombre de ponts", "Prix"]
    assert any(i.kind != "trame" for i in w.copilot_items)
    wait(app, lambda: len(calls["trames"]) > n and not w.copilot_busy)
    assert calls["trames"][-1] == "Garage" and w.cfg.trame_active == "Garage"
    w.prospect.setText("Garage Dupont & Fils")  # renommé à la fin
    w.toggle_record()
    wait(app, lambda: w.state == "idle")
    wait(app, lambda: calls["final"] == [False, True] or calls["final"] == [True, False] or len(calls["final"]) >= 2)
    wait(app, lambda: w.copy_btn.isEnabled())

    d = w.view_dir
    assert d.name.endswith("_garage-dupont-fils")
    for f in ("audio.wav", "transcript_brut.txt", "transcript_diarise.md", "recap_final.md", "recap_live.md", "meta.json"):
        assert (d / f).exists(), f
    brut = (d / "transcript_brut.txt").read_text(encoding="utf-8")
    assert "salariés" in brut and brut.startswith("[00:00]")
    cr = (d / "recap_final.md").read_text(encoding="utf-8")
    assert cr.startswith("# Compte-rendu d'appel — Garage Dupont & Fils")
    w.copy_report()
    assert app.clipboard().text() == w.compte_rendu
    cop = json.loads((d / "copilote.json").read_text(encoding="utf-8"))
    assert cop["offre"]["nom"] == "Offre Pro"
    bilans = {e["id"]: e["bilan"] for e in cop["archive"]}
    assert bilans["t9@Générale"] == "ecartee" and bilans["t1@Générale"] == "non_abordee"
    assert (d / "trame.txt").read_text(encoding="utf-8").startswith("Atelier et nombre de ponts")
    assert any(k.startswith("c1_") for k in bilans)  # les suggestions des premiers cycles restent dans le bilan
    w.main_tabs.setCurrentIndex(1)
    w.history.table.selectRow(0)
    assert "Écartées (1)" in w.history.copilot_view.toPlainText()
    w.main_tabs.setCurrentIndex(0)
    wait(app, lambda: (d / "debrief.md").exists() and "●" in w.recap_tabs.tabText(2))
    # voix inversées corrigées dans le fichier
    assert (d / "transcript_diarise.md").read_text(encoding="utf-8").startswith("**Prospect** [00:00] : Bonjour")
    assert calls["missing"] == "- Prix"  # étape non cochée → « Non abordé »
    w.copy_transcript()
    assert app.clipboard().text().startswith("**Prospect** [00:00]")
    assert "Pense à prévenir" in " ".join(l.text() for l in w.findChildren(gui.QLabel))
    w.close()


def test_unfinished_call_detected(app, tmp_path, monkeypatch):
    from enregistreur import gui
    from enregistreur.audio import CrashSafeWavWriter
    from enregistreur.config import load_config, save_config

    cfg = load_config()
    cfg.calls_dir = str(tmp_path / "appels2")
    save_config(cfg)
    d = Path(cfg.calls_dir) / "2026-12-17_10h00_crash"
    w0 = CrashSafeWavWriter(d / "audio.wav")
    w0.write(np.zeros(16000, np.int16))  # jamais fermé : plantage simulé
    monkeypatch.setattr(gui, "TranscriberClient", FakeTrans)
    started = []
    monkeypatch.setattr(gui.MainWindow, "_start_postcall", lambda self, dd: started.append(dd))
    w = gui.MainWindow()
    w._check_unfinished()
    assert w.retry_btn.text().startswith("Finaliser 1 appel")
    w.retry_btn.click()
    assert started == [d]
    w.close()


def test_history_lists_and_shows_calls(app, tmp_path, monkeypatch):
    import json

    from enregistreur import gui
    from enregistreur.audio import CrashSafeWavWriter
    from enregistreur.config import load_config, save_config

    cfg = load_config()
    cfg.calls_dir = str(tmp_path / "appels3")
    save_config(cfg)
    root = Path(cfg.calls_dir)
    for name, prospect, recap in [
        ("2026-12-16_09h30_garage-dupont", "Garage Dupont", "## En bref\nDémo jeudi."),
        ("2026-12-17_08h08_le-comptoir", "Le Comptoir des Halles", "## Contexte\n- Skello abandonné"),
        ("2026-12-17_11h00_sans-meta", None, None),
    ]:
        d = root / name
        w = CrashSafeWavWriter(d / "audio.wav")
        w.write(np.zeros(16000 * 65, np.int16))
        w.close()
        (d / "transcript_brut.txt").write_text("[00:01] bonjour", encoding="utf-8")
        if prospect:
            (d / "meta.json").write_text(json.dumps({"prospect": prospect, "started": name[:10] + "T" + name[11:13] + ":" + name[14:16]}), encoding="utf-8")
        if recap:
            (d / "recap_final.md").write_text(recap, encoding="utf-8")
    monkeypatch.setattr(gui, "TranscriberClient", FakeTrans)
    w = gui.MainWindow()
    w.main_tabs.setCurrentIndex(1)
    h = w.history
    assert h.table.rowCount() == 3
    assert h.table.item(0, 2).text() == "Sans meta"  # le plus récent en premier
    assert h.table.item(1, 2).text() == "Le Comptoir des Halles"
    assert h.table.item(1, 3).text() == "01:05" and h.table.item(1, 4).text() == "✔"
    h.table.selectRow(1)
    assert "Skello" in h.recap_view.toPlainText()
    assert "bonjour" in h.transcript_view.toPlainText()
    h._copy()
    assert app.clipboard().text().startswith("## Contexte")
    h.search.setText("skello")
    assert h.table.rowCount() == 1
    h.search.setText("introuvable")
    assert h.table.rowCount() == 0
    w.close()


def test_history_debrief_retry_and_regenerate(app, tmp_path, monkeypatch):
    from enregistreur import gui
    from enregistreur.audio import CrashSafeWavWriter
    from enregistreur.config import load_config, save_config
    from enregistreur.recap import RecapResult

    cfg = load_config()
    cfg.calls_dir = str(tmp_path / "appels4")
    save_config(cfg)
    d = Path(cfg.calls_dir) / "2026-12-17_11h12_essai"
    w = CrashSafeWavWriter(d / "audio.wav")
    w.write(np.zeros(16000 * 5, np.int16))
    w.close()
    (d / "transcript_brut.txt").write_text("[00:01] bonjour", encoding="utf-8")
    (d / "recap_final.md").write_text("## En bref\nok", encoding="utf-8")
    (d / "debrief_erreur.txt").write_text("17/12/2026 11:20 : Erreur API Claude (529).", encoding="utf-8")
    monkeypatch.setattr(gui, "TranscriberClient", FakeTrans)
    monkeypatch.setattr(gui, "DEBRIEF_RETRY_S", (0, 0, 0))
    answers = [RecapResult("", "Erreur API Claude (529)."), RecapResult("## Note de l'appel\n7/10")]
    monkeypatch.setattr(gui.recap_mod, "debrief", lambda *a, **k: answers.pop(0))
    win = gui.MainWindow()
    win.main_tabs.setCurrentIndex(1)
    h = win.history
    h.table.selectRow(0)
    assert "529" in h.debrief_view.toPlainText()  # l'échec est expliqué
    assert not h.debrief_btn.isHidden() and h.debrief_btn.isEnabled()
    h.debrief_btn.click()
    wait(app, lambda: (d / "debrief.md").exists() and "7/10" in h.debrief_view.toPlainText())
    assert not answers  # un échec puis un nouvel essai réussi
    assert not (d / "debrief_erreur.txt").exists()
    assert not h.debrief_btn.isHidden() and h.debrief_btn.text() == "Refaire le débrief"
    # relance sur un appel qui a déjà un débrief : confirmation, puis remplacement
    from PySide6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    answers.append(RecapResult("## Note de l'appel\n8/10"))
    h.debrief_btn.click()
    wait(app, lambda: "8/10" in h.debrief_view.toPlainText())
    assert "8/10" in (d / "debrief.md").read_text(encoding="utf-8")
    win.close()


def test_prospect_name_deduced_when_empty(app, tmp_path, monkeypatch):
    from enregistreur import gui
    from enregistreur.config import load_config, save_config
    from enregistreur.recap import RecapResult

    cfg = load_config()
    cfg.calls_dir = str(tmp_path / "appels")
    cfg.copilot_enabled = False
    save_config(cfg)
    seen = {}
    monkeypatch.setattr(gui, "AudioRecorder", FakeRecorder)
    monkeypatch.setattr(gui, "TranscriberClient", FakeTrans)
    monkeypatch.setattr(gui.recap_mod, "guess_prospect", lambda *a, **k: "Hôtel Les Tilleuls — Karim Benali")

    def final(api, model, me, prospect, transcript, diarized, vocab="", **k):
        seen["prospect"] = prospect
        return RecapResult("## En bref\nTest.")

    monkeypatch.setattr(gui.recap_mod, "final_recap", final)
    posted = []
    monkeypatch.setattr(gui.MainWindow, "_start_postcall", lambda self, d: posted.append(d))
    w = gui.MainWindow()
    w.show()
    w.toggle_record()
    wait(app, lambda: w.recorder.duration_s > 10)
    w.toggle_record()
    wait(app, lambda: posted)
    assert posted[0].name.endswith("_hotel-les-tilleuls-karim-benali"), posted[0].name
    assert w.view_dir == posted[0]
    wait(app, lambda: "prospect" in seen)
    assert seen["prospect"] == "Hôtel Les Tilleuls — Karim Benali"
    assert w.prospect.text() == ""
    w.close()


def test_theme_switch_live(app, tmp_path, monkeypatch):
    from enregistreur import gui
    from enregistreur.config import load_config, save_config
    from enregistreur.theme import T, resolve_dark

    assert resolve_dark("sombre") is True and resolve_dark("clair") is False and resolve_dark("systeme") is None
    cfg = load_config()
    cfg.calls_dir = str(tmp_path / "appels")
    save_config(cfg)
    monkeypatch.setattr(gui, "TranscriberClient", FakeTrans)
    w = gui.MainWindow()
    w.show()
    for choice, dark in (("sombre", True), ("clair", False)):
        w.cfg.theme = choice
        w.restyle()
        assert T["dark"] is dark
        assert app.palette().window().color().name() == T["bg"]
    w.close()


def test_intro_follows_trame_and_settings(app, tmp_path, monkeypatch):
    from enregistreur import config, gui
    from enregistreur.config import load_config, save_config

    monkeypatch.setattr(config, "PRESET_TRAMES", {"Transport": "Taille de la flotte\nPrix"})
    monkeypatch.setattr(config, "PRESET_INTROS", {"Transport": "Présentation | Bonjour, {moi}, spécialiste transport."})

    cfg = load_config()
    cfg.calls_dir = str(tmp_path / "appels")
    save_config(cfg)
    monkeypatch.setattr(gui, "TranscriberClient", FakeTrans)
    w = gui.MainWindow()
    p = w.copilot_panel
    assert p._intro[0][1].startswith("Bonjour, ") and "transport" not in p._intro[0][1] and p.intro_active
    w.trame_combo.setCurrentText("Transport")
    assert "spécialiste transport" in p._intro[0][1] and w.cfg.trame_active == "Transport"
    # Réglages : l'éditeur d'intro suit la trame affichée, et une intro vide reprend celle de la générale
    dlg = gui.SettingsDialog(w.cfg, w)
    assert "spécialiste transport" in dlg.intro.toPlainText()
    dlg.trame_pick.setCurrentText("Générale")
    assert dlg.intro.toPlainText() == gui.copilot_mod.DEFAULT_INTRO  # pré-rempli, à retoucher
    dlg.trame_pick.setCurrentText("Transport")
    dlg.trame_pick.setCurrentText("Générale")
    assert dlg.apply().intro_script == ""  # texte par défaut non modifié : rien d'enregistré en dur
    dlg.intro.setPlainText("Bonjour | Salut, ici {moi}.")
    dlg.trame_pick.setCurrentText("Transport")
    dlg.intro.setPlainText("")
    dlg.trames["Transport & logistique"] = "Flotte"
    dlg.trame_pick.addItem("Transport & logistique")
    dlg.trame_pick.setCurrentText("Transport & logistique")
    assert "« Transport & logistique »" in dlg.intro_label.text()  # pas de « &amp; »
    c = dlg.apply()
    assert c.intro_script == "Bonjour | Salut, ici {moi}." and "Transport" not in c.intros
    w.close()


def test_steps_editor_add_move_remove(app):
    from enregistreur.steps_editor import StepsEditor

    e = StepsEditor()
    e.setPlainText("Effectif\n\nOutils\n- Prix")
    assert [r.num.text() for r in e.rows] == ["1.", "2.", "3."]
    e.rows[2].up.click()  # « Prix » remonte
    assert e.toPlainText() == "Effectif\nPrix\nOutils"
    r = e.add_step(after=e.rows[0])
    r.text.setText("Douleur")
    assert e.toPlainText() == "Effectif\nDouleur\nPrix\nOutils"
    e.rows[0].rm.click()
    assert e.toPlainText() == "Douleur\nPrix\nOutils" and not e.rows[0].up.isEnabled()
    e.add_step()  # étape vide : ignorée
    assert e.toPlainText().count("\n") == 2
    i = StepsEditor(with_title=True)
    i.setPlainText("Présentation | Bonjour, ici {moi}.\nPhrase sans titre")
    i.rows[0].title.setText("Accueil | salut")
    assert i.toPlainText() == "Accueil / salut | Bonjour, ici {moi}.\nPhrase sans titre"

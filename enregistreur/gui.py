"""Fenêtre principale."""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QSpinBox, QSplitter, QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from . import copilot as copilot_mod
from . import recap as recap_mod
from .copilot_panel import CopilotPanel
from .steps_editor import StepsEditor
from .audio import AudioRecorder, list_input_devices, repair_wav
from .mdrender import md_to_html
from .config import GENERAL_TRAME, Config, app_root, load_config, save_config, voice_sample_path
from .session import TranscriptLog, create_call_dir, rename_call_dir, unfinished_calls
from .streaming import fmt_ts

DEBRIEF_RETRY_S = (20, 60, 0)
DEBRIEF_TAB = 2  # onglets de droite : Récap, Transcription, Débrief  # attente entre deux essais du débrief

CONSENT = "Pense à prévenir ton interlocuteur que l'appel est enregistré."


def asset(name: str) -> Path:
    return app_root() / "assets" / name


# ---------------------------------------------------------------- transcription

class TranscriberClient:
    """Pilote le processus de transcription ; survit à ses plantages."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.ctx = mp.get_context("spawn")
        self.proc = None
        self.in_q = None
        self.out_q = None
        self.ready = False
        self.restarts = 0

    def start(self) -> None:
        self.ready = False
        self.in_q = self.ctx.Queue()
        self.out_q = self.ctx.Queue()
        from .transcriber_worker import run

        self.proc = self.ctx.Process(target=run, args=(self.in_q, self.out_q, asdict(self.cfg)), daemon=True)
        self.proc.start()

    def alive(self) -> bool:
        return self.proc is not None and self.proc.is_alive()

    def send(self, msg) -> None:
        if self.alive():
            try:
                self.in_q.put(msg)
            except Exception:
                pass

    def poll(self) -> list:
        out = []
        if self.out_q is None:
            return out
        try:
            while True:
                out.append(self.out_q.get_nowait())
        except (queue.Empty, OSError, EOFError):
            pass
        return out

    def stop(self) -> None:
        self.send(("quit",))
        if self.proc is not None:
            self.proc.join(timeout=2)
            if self.proc.is_alive():
                self.proc.terminate()


# ---------------------------------------------------------------- signaux inter-threads

class Bus(QObject):
    live_recap = Signal(str, str, str)  # call_dir, texte, erreur
    final_recap = Signal(str, str, str, bool)  # call_dir, markdown, erreur, diarisé
    post_progress = Signal(str, str)  # call_dir, message
    post_done = Signal(str, bool)  # call_dir, ok
    copilot = Signal(str, object, str)  # call_dir, liste de suggestions, erreur
    prospect_guess = Signal(str, str, str)  # call_dir, nom déduit, transcript
    diar_checked = Signal(str, str, bool)  # call_dir, transcript (étiquettes vérifiées), diarisé
    debrief = Signal(str, str, str)  # call_dir, markdown, erreur


# ---------------------------------------------------------------- réglages

class SettingsDialog(QDialog):
    def __init__(self, cfg: Config, parent=None, recording: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Réglages")
        self.cfg = cfg
        self.setMinimumWidth(680)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)

        self.api_key = QLineEdit(cfg.anthropic_api_key)
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setPlaceholderText("sk-ant-…  (ou variable ANTHROPIC_API_KEY)")
        form.addRow("Clé API Claude", self.api_key)
        models = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
        self.model_live = QComboBox()
        self.model_live.setEditable(True)
        self.model_live.addItems(models)
        self.model_live.setCurrentText(cfg.claude_model_live)
        form.addRow("Modèle du récap en direct", self.model_live)
        self.model_final = QComboBox()
        self.model_final.setEditable(True)
        self.model_final.addItems(models)
        self.model_final.setCurrentText(cfg.claude_model_final)
        form.addRow("Modèle du compte-rendu final", self.model_final)
        self.interval = QSpinBox()
        self.interval.setRange(20, 300)
        self.interval.setSuffix(" s")
        self.interval.setValue(cfg.recap_interval_s)
        form.addRow("Mise à jour du récap", self.interval)

        self.mic = QComboBox()
        self.mic.addItem("Micro par défaut de Windows", "")
        for n in list_input_devices():
            self.mic.addItem(n, n)
        i = self.mic.findData(cfg.input_device)
        self.mic.setCurrentIndex(max(0, i))
        form.addRow("Micro", self.mic)

        self.my_name = QLineEdit(cfg.my_name)
        form.addRow("Ton prénom (étiquette)", self.my_name)

        self.live_model = QComboBox()
        self.live_model.setEditable(True)
        self.live_model.addItems(["large-v3-turbo", "large-v3", "medium", "small"])
        self.live_model.setCurrentText(cfg.live_model)
        form.addRow("Modèle Whisper en direct", self.live_model)
        self.device = QComboBox()
        self.device.addItems(["cuda", "cpu"])
        self.device.setCurrentText(cfg.live_device)
        form.addRow("Calcul en direct", self.device)
        self.post_model = QComboBox()
        self.post_model.setEditable(True)
        self.post_model.addItems(["large-v3", "large-v3-turbo"])
        self.post_model.setCurrentText(cfg.post_model)
        form.addRow("Modèle Whisper après l'appel", self.post_model)
        self.hf = QLineEdit(cfg.hf_token)
        self.hf.setEchoMode(QLineEdit.Password)
        self.hf.setPlaceholderText("hf_…  (diarisation pyannote)")
        form.addRow("Jeton Hugging Face", self.hf)

        self.vocab = QLineEdit(cfg.vocabulary)
        self.vocab.setPlaceholderText("Noms propres, produits, sigles… ex. noms de vos produits, sigles, concurrents")
        form.addRow("Vocabulaire métier", self.vocab)

        row = QHBoxLayout()
        self.calls_dir = QLineEdit(cfg.calls_dir)
        self.calls_dir.setPlaceholderText(str(app_root() / "appels"))
        b = QPushButton("…")
        b.clicked.connect(self._pick_dir)
        row.addWidget(self.calls_dir)
        row.addWidget(b)
        form.addRow("Dossier des appels", row)

        self.theme = QComboBox()
        for label, val in (("Comme Windows", "systeme"), ("Clair", "clair"), ("Sombre", "sombre")):
            self.theme.addItem(label, val)
        self.theme.setCurrentIndex(max(0, self.theme.findData(cfg.theme)))
        form.addRow("Apparence", self.theme)

        self.font_pt = QSpinBox()
        self.font_pt.setRange(11, 32)
        self.font_pt.setValue(cfg.recap_font_pt)
        form.addRow("Taille du texte du récap", self.font_pt)

        # échantillon de voix
        vrow = QHBoxLayout()
        self.voice_status = QLabel()
        self._refresh_voice()
        self.voice_btn = QPushButton("Enregistrer (25 s)")
        self.voice_btn.clicked.connect(self._record_voice)
        self.voice_btn.setEnabled(not recording)
        vrow.addWidget(self.voice_status, 1)
        vrow.addWidget(self.voice_btn)
        form.addRow("Échantillon de voix", vrow)

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setText("Enregistrer")
        bb.button(QDialogButtonBox.Save).setObjectName("primary")
        bb.button(QDialogButtonBox.Cancel).setText("Annuler")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        general = QWidget()
        general.setLayout(form)

        cop = QWidget()
        cl = QVBoxLayout(cop)
        self.cop_enabled = QCheckBox("Afficher le copilote pendant l'appel (questions, relances, réponses suggérées)")
        self.cop_enabled.setChecked(cfg.copilot_enabled)
        cl.addWidget(self.cop_enabled)
        r = QHBoxLayout()
        r.addWidget(QLabel("Nouvelles suggestions toutes les"))
        self.cop_interval = QSpinBox()
        self.cop_interval.setRange(10, 120)
        self.cop_interval.setSuffix(" s")
        self.cop_interval.setValue(cfg.copilot_interval_s)
        r.addWidget(self.cop_interval)
        r.addStretch(1)
        cl.addLayout(r)
        lb = QLabel("<b>Mes offres</b> — une section par offre (« OFFRE : Nom »), avec sa cible, les signaux qui "
                    "la désignent, prix, arguments et réponses aux objections. Le copilote choisit l'offre la plus "
                    "adaptée au prospect et n'invente rien d'autre.")
        lb.setWordWrap(True)
        cl.addWidget(lb)
        self.offer = QPlainTextEdit(cfg.offer_context)
        self.offer.setObjectName("field")
        self.offer.setPlaceholderText(
            "ex.\nOffre Pro : logiciel de suivi des devis pour les PME de services.\n"
            "Prix : … € par utilisateur et par mois, engagement, essai gratuit…\n"
            "Gain moyen constaté chez les clients : …\n"
            "Objection « on a déjà Excel » : ce que tu réponds d'habitude…")
        cl.addWidget(self.offer, 2)

        # ---- onglet Trames : les étapes de chaque trame et son introduction, une étape par champ
        tw = QWidget()
        tl = QVBoxLayout(tw)
        tl.setSpacing(8)
        lb = QLabel("Choisis la trame à modifier. Tu la sélectionnes ensuite avant ou pendant l'appel (menu « Trame » "
                    "à gauche) ; le copilote coche chaque étape quand elle est abordée et adapte les questions au "
                    "type de prospect.")
        lb.setWordWrap(True)
        lb.setObjectName("secondary")
        tl.addWidget(lb)
        self.trames = dict(cfg.trames)
        self.trame_active = cfg.trame_active
        tr = QHBoxLayout()
        self.trame_pick = QComboBox()
        self.trame_pick.addItems(list(self.trames))
        tr.addWidget(self.trame_pick, 1)
        for label, slot in (("Nouvelle", self._new_trame), ("Renommer", self._rename_trame),
                            ("Supprimer", self._delete_trame)):
            b = QPushButton(label)
            b.clicked.connect(slot)
            tr.addWidget(b)
        tl.addLayout(tr)
        tl.addSpacing(6)
        cap = QLabel("ÉTAPES DE LA DÉCOUVERTE")
        cap.setObjectName("caption")
        tl.addWidget(cap)
        self.steps_hint = QLabel("Un intitulé court par étape. Entrée = nouvelle étape en dessous ; ↑ ↓ pour "
                                 "réordonner.")
        self.steps_hint.setWordWrap(True)
        self.steps_hint.setObjectName("secondary")
        tl.addWidget(self.steps_hint)
        self.script = StepsEditor(text_ph="ex. Outils et méthode actuels")
        tl.addWidget(self.script, 5)
        tl.addSpacing(6)
        cap = QLabel("INTRODUCTION DE L'APPEL")
        cap.setObjectName("caption")
        tl.addWidget(cap)
        self.intro_label = QLabel()
        self.intro_label.setWordWrap(True)
        self.intro_label.setObjectName("secondary")
        self.intro_label.setTextFormat(Qt.PlainText)  # un nom de trame peut contenir « & » ou « < »
        tl.addWidget(self.intro_label)
        # introduction propre à chaque trame ; celle de « Générale » sert aux trames qui n'en ont pas
        self.intros = {k: v for k, v in dict(cfg.intros).items() if k in self.trames}
        self.intros[GENERAL_TRAME] = cfg.intro_script
        self.intro = StepsEditor(with_title=True, add_label="+ Ajouter une étape d'introduction",
                                 title_ph="Titre (ex. Présentation)", text_ph="Phrase à dire, mot pour mot")
        tl.addWidget(self.intro, 4)
        self._trame_shown = ""
        self.trame_pick.currentTextChanged.connect(self._show_trame)
        self.trame_pick.setCurrentText(cfg.trame_active)
        self._show_trame(self.trame_pick.currentText())

        tabs = QTabWidget()
        tabs.addTab(general, "Général")
        tabs.addTab(cop, "Copilote")
        tabs.addTab(tw, "Trames")
        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        lay.addWidget(bb)

    # ---- trames
    def _keep_trame(self) -> None:
        name = self._trame_shown
        if name in self.trames:
            text = self.script.toPlainText().strip()
            self.trames[name] = "" if name == GENERAL_TRAME and text == copilot_mod.DEFAULT_TRAME else text
            intro = self.intro.toPlainText().strip()
            # texte identique à celui hérité = rien de propre (suit les futures modifications)
            inherited = (copilot_mod.DEFAULT_INTRO if name == GENERAL_TRAME
                         else self.intros.get(GENERAL_TRAME, "").strip() or copilot_mod.DEFAULT_INTRO)
            self.intros[name] = "" if intro == inherited.strip() else intro

    def _show_trame(self, name: str) -> None:
        if not name:
            return
        self._keep_trame()
        self._trame_shown = name
        self.script.setPlainText(copilot_mod.trame_text(self.trames, name) if name == GENERAL_TRAME
                                 else self.trames.get(name, ""))
        general = self.intros.get(GENERAL_TRAME, "").strip() or copilot_mod.DEFAULT_INTRO
        if name == GENERAL_TRAME:
            self.intro_label.setText("Affichée au début de l'appel, avant la découverte. {moi} = ton prénom. "
                                     "Toutes les étapes supprimées = introduction par défaut.")
        else:
            self.intro_label.setText(f"Affichée au début de l'appel quand la trame « {name} » est choisie. "
                                     "Toutes les étapes supprimées = même introduction que la trame « Générale ».")
        # texte réellement utilisé, déjà dans le champ : il suffit de le retoucher
        self.intro.setPlainText(self.intros.get(name, "").strip() or general)

    def _ask_name(self, title: str, current: str = "") -> str:
        name, ok = QInputDialog.getText(self, title, "Nom de la trame (ex. Restauration, Cabinet comptable) :",
                                        text=current)
        name = name.strip() if ok else ""
        if name and name in self.trames and name != current:
            QMessageBox.warning(self, title, f"Une trame « {name} » existe déjà.")
            return ""
        return name

    def _new_trame(self) -> None:
        name = self._ask_name("Nouvelle trame")
        if not name:
            return
        self._keep_trame()
        # on part de la trame affichée, plus simple à adapter qu'une page blanche
        self.trames[name] = self.script.toPlainText().strip()
        self.trame_pick.addItem(name)
        self.trame_pick.setCurrentText(name)

    def _rename_trame(self) -> None:
        old = self.trame_pick.currentText()
        if old == GENERAL_TRAME:
            QMessageBox.information(self, "Renommer", "La trame « Générale » garde son nom.")
            return
        name = self._ask_name("Renommer la trame", old)
        if not name or name == old:
            return
        self._keep_trame()
        self.trames = {(name if k == old else k): v for k, v in self.trames.items()}
        if old in self.intros:
            self.intros[name] = self.intros.pop(old)
        if self.trame_active == old:
            self.trame_active = name
        self._trame_shown = name
        self.trame_pick.setItemText(self.trame_pick.currentIndex(), name)

    def _delete_trame(self) -> None:
        name = self.trame_pick.currentText()
        if name == GENERAL_TRAME:
            QMessageBox.information(self, "Supprimer", "La trame « Générale » ne peut pas être supprimée "
                                    "(vide-la pour revenir à la trame par défaut).")
            return
        if QMessageBox.question(self, "Supprimer", f"Supprimer la trame « {name} » ?") != QMessageBox.Yes:
            return
        self.trames.pop(name, None)
        self.intros.pop(name, None)
        self._trame_shown = ""
        self.trame_pick.removeItem(self.trame_pick.currentIndex())

    def _pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Dossier des appels")
        if d:
            self.calls_dir.setText(d)

    def _refresh_voice(self):
        p = voice_sample_path()
        self.voice_status.setText("✔ enregistré" if p.exists() else "aucun (identification par volume)")

    def _record_voice(self):
        dlg = VoiceSampleDialog(self.mic.currentData() or "", self)
        dlg.exec()
        self._refresh_voice()

    def apply(self) -> Config:
        c = self.cfg
        c.anthropic_api_key = self.api_key.text().strip()
        c.claude_model_live = self.model_live.currentText().strip()
        c.claude_model_final = self.model_final.currentText().strip()
        c.recap_interval_s = self.interval.value()
        c.input_device = self.mic.currentData() or ""
        c.my_name = self.my_name.text().strip() or "Moi"
        c.live_model = self.live_model.currentText().strip()
        c.live_device = self.device.currentText()
        c.post_model = self.post_model.currentText().strip()
        c.hf_token = self.hf.text().strip()
        c.vocabulary = self.vocab.text().strip()
        c.calls_dir = self.calls_dir.text().strip()
        c.recap_font_pt = self.font_pt.value()
        c.theme = self.theme.currentData() or "systeme"
        c.copilot_enabled = self.cop_enabled.isChecked()
        c.copilot_interval_s = self.cop_interval.value()
        c.offer_context = self.offer.toPlainText().strip()
        self._keep_trame()
        c.trames = dict(self.trames)
        c.trame_active = self.trame_active if self.trame_active in self.trames else GENERAL_TRAME
        c.intro_script = self.intros.get(GENERAL_TRAME, "").strip()
        c.intros = {k: v.strip() for k, v in self.intros.items() if k != GENERAL_TRAME and k in self.trames and v.strip()}
        return c


VOICE_TEXT = (
    "Bonjour, je vous appelle au sujet de la gestion de vos plannings. "
    "Aujourd'hui, combien de personnes travaillent dans votre établissement, "
    "et comment organisez-vous les horaires de la semaine ? "
    "Je vous propose qu'on regarde ensemble ce qui vous prend le plus de temps, "
    "puis je vous envoie une proposition chiffrée par e-mail avant vendredi."
)


class VoiceSampleDialog(QDialog):
    SECONDS = 25

    def __init__(self, device: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Échantillon de voix")
        self.device = device
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Seul(e), téléphone éloigné, parle normalement en lisant ce texte :"))
        t = QLabel(VOICE_TEXT)
        t.setWordWrap(True)
        t.setStyleSheet("font-size: 15pt; padding: 12px;")
        lay.addWidget(t)
        self.info = QLabel("")
        lay.addWidget(self.info)
        self.btn = QPushButton("Démarrer")
        self.btn.clicked.connect(self._start)
        lay.addWidget(self.btn)
        self.rec = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.t0 = 0.0
        self.tmp = voice_sample_path().with_suffix(".tmp.wav")

    def _start(self):
        self.btn.setEnabled(False)
        self.rec = AudioRecorder(self.tmp, self.device)
        try:
            self.rec.start()
        except Exception as e:  # noqa: BLE001
            self.info.setText(f"Micro indisponible : {e}")
            self.btn.setEnabled(True)
            return
        self.t0 = time.monotonic()
        self.timer.start(200)

    def _tick(self):
        left = self.SECONDS - (time.monotonic() - self.t0)
        self.info.setText(f"Enregistrement… {max(0, int(left))} s   (niveau {self.rec.level_db:.0f} dB)")
        if left <= 0:
            self.timer.stop()
            self.rec.stop()
            os.replace(self.tmp, voice_sample_path())
            self.info.setText("✔ Échantillon enregistré.")
            self.btn.setText("Fermer")
            self.btn.clicked.disconnect()
            self.btn.clicked.connect(self.accept)
            self.btn.setEnabled(True)

    def reject(self):
        if self.rec is not None and self.timer.isActive():
            self.timer.stop()
            self.rec.stop()
            self.tmp.unlink(missing_ok=True)
        super().reject()


# ---------------------------------------------------------------- fenêtre principale

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.bus = Bus()
        self.bus.live_recap.connect(self._on_live_recap)
        self.bus.final_recap.connect(self._on_final_recap)
        self.bus.post_progress.connect(self._on_post_progress)
        self.bus.post_done.connect(self._on_post_done)
        self.bus.copilot.connect(self._on_copilot)
        self.bus.prospect_guess.connect(self._on_prospect_guess)
        self.bus.diar_checked.connect(self._on_diar_checked)
        self.bus.debrief.connect(self._on_debrief)

        self.recorder: Optional[AudioRecorder] = None
        self.call_dir: Optional[Path] = None  # appel en cours
        self.view_dir: Optional[Path] = None  # appel affiché (en cours ou dernier)
        self.call_id = 0
        self.started: Optional[datetime] = None
        self.tlog: Optional[TranscriptLog] = None
        self.state = "idle"  # idle | recording | finalizing
        self.flush_deadline = 0.0
        self.live_text = ""
        self.recap_busy = False
        self.recap_sent_len = 0
        self.compte_rendu = ""
        self.live_ok = False
        self.copilot_items: list = []
        self.copilot_archive: dict = {}  # toutes les suggestions montrées pendant l'appel (bilan dans l'Historique)
        self.copilot_trame_name = ""
        self.copilot_offer: dict = {}
        self.copilot_busy = False
        self.copilot_sent_len = -1
        self.copilot_cycle = 0
        self.copilot_force = False

        self.setWindowTitle("Appels prospects")
        if asset("icon.ico").exists():
            self.setWindowIcon(QIcon(str(asset("icon.ico"))))
        self.resize(1480, 860)
        self._build_ui()

        self.trans = TranscriberClient(self.cfg)
        self.trans.start()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(100)
        self.recap_timer = QTimer(self)
        self.recap_timer.timeout.connect(self._maybe_live_recap)
        self.copilot_timer = QTimer(self)
        self.copilot_timer.timeout.connect(self._maybe_copilot)

        QShortcut(QKeySequence("F9"), self, activated=self.toggle_record)
        QTimer.singleShot(1500, self._check_unfinished)

    # ---- UI
    def _build_ui(self):
        from .theme import T, card, set_icon

        # ---- colonne de gauche : prospect, enregistrement, état
        left = card()
        left.setFixedWidth(256)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(18, 18, 18, 16)
        ll.setSpacing(6)
        cap = QLabel("NOM DU PROSPECT")
        cap.setObjectName("caption")
        ll.addWidget(cap)
        self.prospect = QLineEdit()
        self.prospect.setObjectName("big")
        self.prospect.setPlaceholderText("ex. Boulangerie Martin")
        ll.addWidget(self.prospect)
        ll.addSpacing(8)
        cap = QLabel("TRAME")
        cap.setObjectName("caption")
        ll.addWidget(cap)
        self.trame_combo = QComboBox()
        self.trame_combo.setToolTip("Trame d'appel suivie par le copilote (modifiable dans Réglages → Copilote).\n"
                                    "Tu peux en changer pendant l'appel.")
        self._fill_trame_combo()
        self.trame_combo.currentTextChanged.connect(self._on_trame_chosen)
        ll.addWidget(self.trame_combo)
        ll.addSpacing(12)

        self.rec_btn = QPushButton("●  Enregistrer")
        self.rec_btn.setMinimumHeight(72)
        self.rec_btn.setCursor(Qt.PointingHandCursor)
        self.rec_btn.clicked.connect(self.toggle_record)
        self._style_rec_btn(False)
        ll.addWidget(self.rec_btn)
        hint = QLabel("F9 pour démarrer ou arrêter")
        hint.setObjectName("secondary")
        ll.addWidget(hint, 0, Qt.AlignHCenter)

        self.duration = QLabel("00:00")
        self.duration.setObjectName("timer")
        self.duration.setAlignment(Qt.AlignCenter)
        ll.addWidget(self.duration)
        cap = QLabel("NIVEAU MICRO")
        cap.setObjectName("caption")
        ll.addWidget(cap)
        self.level = QProgressBar()
        self.level.setRange(0, 60)
        self.level.setTextVisible(False)
        self.level.setFixedHeight(6)
        self.level.setStyleSheet("QProgressBar, QProgressBar::chunk { border-radius: 3px; }")
        ll.addWidget(self.level)
        ll.addSpacing(14)

        cap = QLabel("ÉTAT")
        cap.setObjectName("caption")
        ll.addWidget(cap)
        self.st_audio = QLabel("Audio : prêt")
        self.st_trans = QLabel("Transcription : démarrage…")
        self.st_recap = QLabel("Récap : en attente")
        self.st_post = QLabel("")
        for w in (self.st_audio, self.st_trans, self.st_recap, self.st_post):
            w.setWordWrap(True)
            w.setObjectName("status")
            ll.addWidget(w)
        ll.addStretch(1)

        self.copy_btn = QPushButton("Copier le compte-rendu")
        self.copy_btn.setObjectName("primary")
        self.copy_btn.setMinimumHeight(40)
        set_icon(self.copy_btn, "copy", "white")
        self.copy_btn.setEnabled(False)
        self.copy_btn.clicked.connect(self.copy_report)
        self.copy_tr_btn = QPushButton("Copier la transcription")
        self.copy_tr_btn.setMinimumHeight(34)
        set_icon(self.copy_tr_btn, "text", "btn_text")
        self.copy_tr_btn.setEnabled(False)
        self.copy_tr_btn.clicked.connect(self.copy_transcript)
        row = QHBoxLayout()
        row.setSpacing(8)
        b1 = QPushButton("  Dossier")
        b1.setObjectName("tinted")
        b1.setToolTip("Ouvrir le dossier de l'appel (audio, transcriptions, compte-rendu)")
        b1.setCursor(Qt.PointingHandCursor)
        set_icon(b1, "folder")
        b1.clicked.connect(self.open_folder)
        b2 = QPushButton("  Réglages")
        b2.setObjectName("tinted")
        b2.setCursor(Qt.PointingHandCursor)
        set_icon(b2, "gear")
        b2.clicked.connect(self.open_settings)
        for b in (b1, b2):
            b.setStyleSheet("padding-left: 8px; padding-right: 8px;")
        row.addWidget(b1, 1)
        row.addWidget(b2, 1)
        ll.addLayout(row)
        self.retry_btn = QPushButton("")
        self.retry_btn.setVisible(False)
        self.retry_btn.clicked.connect(self._process_unfinished)
        ll.addWidget(self.retry_btn)
        consent = QLabel(CONSENT)
        consent.setWordWrap(True)
        consent.setObjectName("secondary")
        ll.addWidget(consent)

        # ---- colonne de droite : récap, transcription et débrief en onglets, puis copier
        rw = card()
        rw.setMinimumWidth(300)
        rl = QVBoxLayout(rw)
        rl.setContentsMargins(14, 12, 12, 12)
        rl.setSpacing(8)
        self.recap_title = QLabel("Récap de l'appel")
        self.recap_title.setObjectName("secondary")
        self.recap_title.setWordWrap(True)
        rl.addWidget(self.recap_title)
        self.recap_view = QTextBrowser()
        self.recap_view.setOpenExternalLinks(False)
        self._render_md("_Le récap apparaîtra ici pendant l'appel, mis à jour toutes les "
                        f"{self.cfg.recap_interval_s} secondes._")
        self._apply_recap_font()
        self.transcript_view = QPlainTextEdit()
        self.transcript_view.setReadOnly(True)
        self.transcript_view.setStyleSheet("font-size: 10pt;")
        tr_page = QWidget()
        tpl = QVBoxLayout(tr_page)
        tpl.setContentsMargins(0, 6, 0, 0)
        tpl.setSpacing(6)
        tpl.addWidget(self.transcript_view, 1)
        tpl.addWidget(self.copy_tr_btn)
        self.debrief_view = QTextBrowser()
        self.recap_tabs = QTabWidget()
        self.recap_tabs.setObjectName("side")
        self.recap_tabs.tabBar().setUsesScrollButtons(False)
        self.recap_tabs.tabBar().setElideMode(Qt.ElideNone)
        self.recap_tabs.addTab(self.recap_view, "Récap")
        self.recap_tabs.addTab(tr_page, "Transcription")
        self.recap_tabs.addTab(self.debrief_view, "Débrief")
        self._reset_debrief()
        rl.addWidget(self.recap_tabs, 1)
        self.last_line = QLabel("")
        self.last_line.setObjectName("lastline")
        self.last_line.setWordWrap(True)
        self.last_line.setVisible(False)
        self._style_last_line()
        rl.addWidget(self.last_line)
        rl.addWidget(self.copy_btn)

        # ---- copilote au centre (la plus grande zone), récap et transcription à droite
        self.copilot_panel = CopilotPanel(self._copilot_font())
        self.copilot_panel.setObjectName("card")
        self.copilot_panel.toggled.connect(self._on_copilot_toggled)
        self.copilot_panel.dismissed.connect(self._on_copilot_dismissed)
        self.copilot_panel.refresh_requested.connect(lambda: self._maybe_copilot(force=True))
        self.copilot_panel.phase_changed.connect(self._on_phase_changed)
        self.copilot_panel.intro_done.connect(lambda: self._maybe_copilot(force=True))
        self.copilot_panel.set_intro(self._intro_steps())
        self.copilot_panel.setVisible(self.cfg.copilot_enabled)
        main = QSplitter(Qt.Horizontal)
        main.setHandleWidth(12)
        main.addWidget(self.copilot_panel)
        main.addWidget(rw)
        main.setStretchFactor(0, 5)
        main.setStretchFactor(1, 2)
        main.setSizes([860, 340])

        central = QWidget()
        central.setObjectName("page")
        h = QHBoxLayout(central)
        h.setContentsMargins(12, 10, 12, 12)
        h.setSpacing(12)
        h.addWidget(left)
        h.addWidget(main, 1)

        from .history import HistoryWidget

        self.main_tabs = QTabWidget()
        self.main_tabs.setObjectName("main")
        self.main_tabs.addTab(central, "Appel")
        self.history = HistoryWidget(lambda: self.cfg.resolved_calls_dir(), lambda: self.cfg.recap_font_pt,
                                     debrief_requester=self._debrief_from_history)
        self.history.setObjectName("page")
        self.main_tabs.addTab(self.history, "Historique")
        self.main_tabs.currentChanged.connect(lambda i: self.history.refresh() if i == 1 else None)
        wrap = QWidget()
        wrap.setObjectName("page")
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(0, 10, 0, 0)
        wl.addWidget(self.main_tabs)
        self.main_tabs.tabBar().setExpanding(False)
        self.setCentralWidget(wrap)

    def _render_md(self, md: str):
        """Markdown → affichage compact : titres à peine plus grands que le texte."""
        from .theme import T

        self._shown_md = md
        self.recap_view.setHtml(md_to_html(md, self._side_pt(), T["dark"]))

    def _style_last_line(self):
        from .theme import T

        self.last_line.setStyleSheet(f"font-size: 9pt; color: {T['text']}; background: {T['inset']};"
                                     " border-radius: 10px; padding: 8px 10px;")

    def _side_pt(self) -> int:
        """Taille du texte de la colonne de droite (récap, débrief) : compacte, le copilote passe avant."""
        return max(9, round(self.cfg.recap_font_pt * 0.6))

    def _apply_recap_font(self):
        f = QFont()
        f.setPointSize(self._side_pt())
        self.recap_view.setFont(f)
        self.recap_view.document().setDefaultFont(f)

    def _style_rec_btn(self, recording: bool):
        from .theme import T

        if recording:
            # comme Dictaphone : carré rouge sur fond neutre pendant l'enregistrement
            self.rec_btn.setText("■   Arrêter")
            css = (f"background: {T['fill']}; color: {T['red']}; border: 2px solid {T['red']};")
        else:
            self.rec_btn.setText("●   Enregistrer")
            css = f"background: {T['red']}; color: white; border: none;"
        self.rec_btn.setStyleSheet(
            f"QPushButton {{ font-size: 20pt; font-weight: 600; border-radius: 22px; {css} }}"
            f" QPushButton:hover {{ opacity: 0.9; }}"
            f" QPushButton:disabled {{ background: {T['fill']}; color: {T['gray']}; border: none; }}"
        )

    # ---- enregistrement
    def toggle_record(self):
        if self.state == "idle":
            self.start_call()
        elif self.state == "recording":
            self.stop_call()

    def start_call(self):
        self.started = datetime.now()
        try:
            root = self.cfg.resolved_calls_dir()
            d = create_call_dir(root, self.started, self.prospect.text())
        except OSError as e:
            QMessageBox.critical(self, "Erreur", f"Impossible de créer le dossier de l'appel : {e}")
            return
        self.call_id += 1
        cid = self.call_id
        self._write_meta(d, finished=False)
        self.tlog = TranscriptLog(d / "transcript_brut.txt")

        def on_block(pcm):
            if self.trans.alive():
                self.trans.in_q.put(("audio", cid, pcm.tobytes()))

        self.trans.send(("reset", cid, 0.0))
        self.recorder = AudioRecorder(d / "audio.wav", self.cfg.input_device, on_block)
        try:
            self.recorder.start()
        except Exception as e:  # noqa: BLE001
            self.tlog.close()
            QMessageBox.critical(self, "Micro", f"Impossible d'ouvrir le micro : {e}")
            self.recorder = None
            return
        self.call_dir = self.view_dir = d
        self.state = "recording"
        self.live_text = ""
        self.recap_sent_len = 0
        self.compte_rendu = ""
        self.copy_btn.setEnabled(False)
        self.copy_tr_btn.setEnabled(True)
        self.transcript_view.clear()
        self.last_line.setVisible(False)
        self._reset_debrief()
        self.recap_title.setText("Récap de l'appel (en direct)")
        self._render_md("_Le récap apparaîtra ici dans moins d'une minute._")
        self.st_post.setText("")
        self._style_rec_btn(True)
        self.recap_timer.start(self.cfg.recap_interval_s * 1000)
        self._start_copilot()

    def stop_call(self):
        self.recap_timer.stop()
        self.copilot_timer.stop()
        self.recorder.stop()
        self.st_audio.setText(f"Audio : enregistré ({fmt_ts(self.recorder.duration_s)})")
        self.state = "finalizing"
        self.rec_btn.setEnabled(False)
        self.rec_btn.setText("Finalisation…")
        self.trans.send(("flush", self.call_id))
        # on attend la fin de la transcription en direct, sans bloquer l'interface
        self.flush_deadline = time.monotonic() + (45 if self.trans.ready else 0)

    def _finish_call(self):
        d = self.call_dir
        dur = self.recorder.duration_s
        self.tlog.close()
        transcript = self.tlog.text()
        self._save_copilot(d)
        new = rename_call_dir(d, self.started, self.prospect.text())
        if new != d:
            d = new
        self.view_dir = d
        self._write_meta(d, finished=True, duration=dur)
        self.state = "idle"
        self.call_dir = None
        self.rec_btn.setEnabled(True)
        self._style_rec_btn(False)
        self.recap_title.setText("Compte-rendu (en cours de rédaction…)")
        if not self.prospect.text().strip() and transcript.strip():
            # nom du prospect non saisi : Claude le déduit du transcript, puis on renomme le dossier
            # AVANT de lancer le traitement d'après l'appel (qui écrit dans ce dossier)
            self.st_recap.setText("Récap : recherche du nom du prospect…")
            cfg = self.cfg

            def work():
                name = recap_mod.guess_prospect(cfg.api_key(), cfg.claude_model_live, cfg.my_name, transcript,
                                                vocab=cfg.vocabulary)
                self.bus.prospect_guess.emit(str(d), name, transcript)

            threading.Thread(target=work, daemon=True).start()
            return
        self._after_call(d, transcript)

    def _on_prospect_guess(self, d: str, name: str, transcript: str):
        dp = Path(d)
        if name:
            meta = self._read_meta(dp)
            try:
                started = datetime.fromisoformat(meta["started"])
                new = rename_call_dir(dp, started, name)
            except (KeyError, ValueError, OSError):
                new = dp
            meta["prospect"] = name
            meta["prospect_auto"] = True
            try:
                (new / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError:
                pass
            if self.view_dir == dp:
                self.view_dir = new
            dp = new
            self.st_recap.setText(f"Récap : prospect identifié — {name}")
        self._after_call(dp, transcript)

    def _write_meta(self, d: Path, finished: bool, duration: float = 0.0):
        meta = {"prospect": self.prospect.text().strip(), "started": self.started.isoformat(),
                "finished": finished, "duration_s": duration}
        (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---- après l'appel : récap final rapide + diarisation en arrière-plan
    def _after_call(self, d: Path, raw_transcript: str):
        meta = self._read_meta(d)
        if raw_transcript.strip():
            self._start_final_recap(d, meta, raw_transcript, diarized=False)
        self._start_postcall(d)

    def _read_meta(self, d: Path) -> dict:
        try:
            return json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except Exception:
            return {"prospect": "", "started": None, "duration_s": 0}

    def _start_final_recap(self, d: Path, meta: dict, transcript: str, diarized: bool):
        cfg = self.cfg
        missing = self._missing_trame(d)
        self.st_recap.setText("Récap : rédaction du compte-rendu final…")

        def work():
            r = recap_mod.final_recap(cfg.api_key(), cfg.claude_model_final, cfg.my_name, meta.get("prospect", ""),
                                      transcript, diarized, vocab=cfg.vocabulary, offers=cfg.offer_context,
                                      missing=missing)
            md = ""
            if not r.error:
                try:
                    started = datetime.fromisoformat(meta["started"]) if meta.get("started") else datetime.now()
                except ValueError:
                    started = datetime.now()
                dur = meta.get("duration_s") or 0
                md = recap_mod.compte_rendu_markdown(meta.get("prospect", ""), f"{started:%d/%m/%Y %H:%M}",
                                                     fmt_ts(dur), r.text)
                (d / "recap_final.md").write_text(md, encoding="utf-8")
            self.bus.final_recap.emit(str(d), md, r.error or "", diarized)

        threading.Thread(target=work, daemon=True).start()

    def _start_postcall(self, d: Path):
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--postcall", str(d)]
        else:
            exe = sys.executable
            if exe.lower().endswith("pythonw.exe"):
                exe = exe[:-5] + ".exe"  # python.exe pour lire la sortie, fenêtre masquée ci-dessous
            cmd = [exe, "-m", "enregistreur", "--postcall", str(d)]
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW

        def work():
            ok = False
            try:
                env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
                p = subprocess.Popen(cmd, cwd=str(app_root()), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, encoding="utf-8", errors="replace", creationflags=flags, env=env)
                with open(d / "postcall_log.txt", "w", encoding="utf-8") as logf:
                    for line in p.stdout:
                        logf.write(line)
                        if line.startswith("PROGRESS "):
                            self.bus.post_progress.emit(str(d), line[9:].strip())
                p.wait()
                ok = p.returncode == 0
            except Exception as e:  # noqa: BLE001
                self.bus.post_progress.emit(str(d), f"Impossible de lancer la diarisation : {e}")
            self.bus.post_done.emit(str(d), ok)

        self.st_post.setText("Après l'appel : démarrage…")
        threading.Thread(target=work, daemon=True).start()

    def _on_post_progress(self, d: str, msg: str):
        if self.view_dir and str(self.view_dir) == d:
            self.st_post.setText(f"Après l'appel : {msg}")

    def _on_post_done(self, d: str, ok: bool):
        dp = Path(d)
        mine = self.view_dir and str(self.view_dir) == d
        diar = dp / "transcript_diarise.md"
        if ok and diar.exists():
            try:
                diarized = bool(json.loads((dp / "postcall.json").read_text(encoding="utf-8")).get("diarized"))
            except (OSError, ValueError):
                diarized = False
            # les lignes « > … » sont des notes techniques, pas des paroles : on ne les envoie pas à Claude
            text = "\n".join(l for l in diar.read_text(encoding="utf-8").splitlines() if not l.startswith(">"))
            if mine:
                self.st_post.setText(
                    "Après l'appel : transcript diarisé prêt, mise à jour du compte-rendu…" if diarized else
                    "Après l'appel : transcription haute qualité prête (sans séparation des voix : "
                    "jeton Hugging Face absent ou diarisation en échec), mise à jour du compte-rendu…")
            if diarized:
                # l'étiquetage automatique des voix peut être inversé : Claude vérifie avant le compte-rendu
                cfg = self.cfg

                def work():
                    t = text
                    try:
                        if recap_mod.labels_inverted(cfg.api_key(), cfg.claude_model_live, cfg.my_name, t):
                            t = recap_mod.swap_labels(t, cfg.my_name)
                            full = recap_mod.swap_labels(diar.read_text(encoding="utf-8"), cfg.my_name)
                            diar.write_text(full, encoding="utf-8")
                    except Exception:  # noqa: BLE001
                        pass
                    self.bus.diar_checked.emit(d, t, True)

                threading.Thread(target=work, daemon=True).start()
            else:
                self._on_diar_checked(d, text, False)
        else:
            if mine:
                self.st_post.setText("Après l'appel : diarisation en échec (voir postcall_log.txt). "
                                     "Le compte-rendu reste basé sur le transcript en direct.")
            brut = dp / "transcript_brut.txt"
            # appel repris après plantage : compte-rendu depuis le transcript en direct s'il existe
            brut_text = brut.read_text(encoding="utf-8") if brut.exists() else ""
            if not (dp / "recap_final.md").exists() and brut_text.strip():
                self._start_final_recap(dp, self._read_meta(dp), brut_text, diarized=False)
            if brut_text.strip():
                self._start_debrief(dp, self._read_meta(dp), brut_text, diarized=False)
        self._next_unfinished()

    def _on_diar_checked(self, d: str, text: str, diarized: bool):
        dp = Path(d)
        meta = self._read_meta(dp)
        self._start_final_recap(dp, meta, text, diarized=diarized)
        self._start_debrief(dp, meta, text, diarized=diarized)

    # ---- débrief coaching (pour l’utilisateur, pas pour le CRM)
    def _reset_debrief(self):
        self._debrief_md = ""
        self.recap_tabs.setTabText(DEBRIEF_TAB, "Débrief")
        self.debrief_view.setHtml(md_to_html(
            "_Après l'appel, tu trouveras ici ton débrief : ce qui a bien marché, ce qui a manqué, "
            "les phrases que tu aurais pu dire et quoi travailler pour le prochain appel._",
            self._side_pt(), self._dark()))

    def _dark(self) -> bool:
        from .theme import T

        return T["dark"]

    def _trame_text(self, d: Path | None = None) -> str:
        # la trame réellement suivie pendant cet appel, sinon celle choisie aujourd'hui
        if d is not None:
            try:
                saved = (d / "trame.txt").read_text(encoding="utf-8").strip()
                if saved:
                    return saved
            except OSError:
                pass
        return copilot_mod.trame_text(self.cfg.trames, self.cfg.trame_active)

    def _fill_trame_combo(self):
        self.trame_combo.blockSignals(True)
        self.trame_combo.clear()
        self.trame_combo.addItems(list(self.cfg.trames))
        self.trame_combo.setCurrentText(self.cfg.trame_active)
        self.trame_combo.blockSignals(False)

    def _on_trame_chosen(self, name: str):
        if not name or name == self.cfg.trame_active:
            return
        self.cfg.trame_active = name
        save_config(self.cfg)
        self._refresh_intro()
        if self.state == "recording":
            self._switch_trame()

    def _switch_trame(self):
        """Changement de trame en cours d'appel : nouvelles étapes, le reste des suggestions est gardé."""
        if self.call_dir is not None:
            self._save_copilot(self.call_dir)
        old = self.copilot_trame_name
        for k in [k for k, i in self.copilot_archive.items() if i.kind == "trame" and "@" not in k]:
            it = self.copilot_archive.pop(k)
            it.id = f"{k}@{old}"  # l'ancienne trame reste dans le bilan, sans collision avec la nouvelle
            self.copilot_archive[it.id] = it
        new = copilot_mod.trame_items(self._trame_text())
        self.copilot_items = copilot_mod.sort_items(new + [i for i in self.copilot_items if i.kind != "trame"])
        self.copilot_trame_name = self.cfg.trame_active
        self._write_trame()
        self.copilot_panel.set_items(self.copilot_items)
        self.copilot_panel.status.setText(f"Copilote : trame « {self.cfg.trame_active} »…")
        self._maybe_copilot(force=True)

    def _write_trame(self):
        if self.call_dir is not None:
            try:
                (self.call_dir / "trame.txt").write_text(self._trame_text() + "\n", encoding="utf-8")
            except OSError:
                pass

    def _missing_trame(self, d: Path) -> str:
        try:
            data = json.loads((d / "copilote.json").read_text(encoding="utf-8"))
            items = data.get("items", []) if isinstance(data, dict) else data
            return "\n".join(f"- {i['text']}" for i in items
                             if i.get("kind") == "trame" and not i.get("checked") and not i.get("dismissed"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return ""

    def _start_debrief(self, d: Path, meta: dict, transcript: str, diarized: bool):
        cfg = self.cfg
        trame = self._trame_text(d)
        if self.view_dir == d:
            self.recap_tabs.setTabText(DEBRIEF_TAB, "Débrief (en cours…)")

        def work():
            # jusqu'à 3 essais : l'API peut être saturée (le compte-rendu final part en même temps)
            r = None
            for attempt in range(3):
                r = recap_mod.debrief(cfg.api_key(), cfg.claude_model_final, cfg.my_name, meta.get("prospect", ""),
                                      transcript, diarized, vocab=cfg.vocabulary, offers=cfg.offer_context,
                                      trame=trame)
                if not r.error or "Clé API" in r.error or "refusé" in r.error:
                    break
                time.sleep(DEBRIEF_RETRY_S[attempt])
            err_file = d / "debrief_erreur.txt"
            if r.error:
                try:
                    err_file.write_text(f"{datetime.now():%d/%m/%Y %H:%M} : {r.error}\n", encoding="utf-8")
                except OSError:
                    pass
            else:
                err_file.unlink(missing_ok=True)
            md = ""
            if not r.error:
                try:
                    started = datetime.fromisoformat(meta["started"]) if meta.get("started") else datetime.now()
                except ValueError:
                    started = datetime.now()
                md = (f"# Débrief coaching — {meta.get('prospect') or 'Prospect'}\n"
                      f"_{started:%d/%m/%Y %H:%M}_\n\n{r.text}\n")
                try:
                    (d / "debrief.md").write_text(md, encoding="utf-8")
                except OSError:
                    pass
            self.bus.debrief.emit(str(d), md, r.error or "")

        threading.Thread(target=work, daemon=True).start()

    def _debrief_from_history(self, d: Path) -> bool:
        """Relance le débrief d'un appel passé (bouton de l'Historique). False s'il n'y a pas de transcript."""
        diar = d / "transcript_diarise.md"
        diarized = False
        text = ""
        if diar.exists():
            text = "\n".join(l for l in diar.read_text(encoding="utf-8").splitlines() if not l.startswith(">"))
            try:
                diarized = bool(json.loads((d / "postcall.json").read_text(encoding="utf-8")).get("diarized"))
            except (OSError, ValueError):
                diarized = False
        if not text.strip() and (d / "transcript_brut.txt").exists():
            text = (d / "transcript_brut.txt").read_text(encoding="utf-8")
        if not text.strip():
            return False
        self._start_debrief(d, self._read_meta(d), text, diarized=diarized)
        return True

    def _on_debrief(self, d: str, md: str, err: str):
        self.history.on_debrief_done(d)
        if not (self.view_dir and str(self.view_dir) == d):
            return
        if err:
            self.recap_tabs.setTabText(DEBRIEF_TAB, "Débrief (erreur)")
            self.debrief_view.setHtml(md_to_html(f"_Débrief indisponible : {err}_", 13, self._dark()))
            return
        self.recap_tabs.setTabText(DEBRIEF_TAB, "Débrief ●")
        self._debrief_md = md
        self.debrief_view.setHtml(md_to_html(md, self._side_pt(), self._dark()))

    def _on_final_recap(self, d: str, md: str, err: str, diarized: bool):
        if self.main_tabs.currentIndex() == 1:
            self.history.refresh()
        mine = self.view_dir and str(self.view_dir) == d
        if not mine:
            return
        if err:
            self.st_recap.setText(f"Récap final : {err}")
            return
        self.compte_rendu = md
        self._render_md(md)
        self.copy_btn.setEnabled(True)
        if diarized:
            self.recap_title.setText("Compte-rendu final (transcript diarisé)")
            self.st_post.setText("Après l'appel : terminé ✔")
        elif (Path(d) / "postcall.json").exists():
            self.recap_title.setText("Compte-rendu final (transcription haute qualité, voix non séparées)")
            self.st_post.setText("Après l'appel : terminé ✔ (sans séparation des voix)")
        else:
            self.recap_title.setText("Compte-rendu (diarisation en cours, mise à jour automatique)")
        self.st_recap.setText(f"Récap : compte-rendu prêt à {datetime.now():%H:%M}")

    # ---- récap en direct
    def _maybe_live_recap(self):
        if self.state != "recording" or self.recap_busy or not self.tlog:
            return
        transcript = self.tlog.text()
        if len(transcript) - self.recap_sent_len < 40:
            return
        self.recap_busy = True
        self.recap_sent_len = len(transcript)
        d = str(self.call_dir)
        cfg = self.cfg
        prospect = self.prospect.text().strip()
        previous = self.live_text
        self.st_recap.setText("Récap : mise à jour…")

        def work():
            r = recap_mod.live_recap(cfg.api_key(), cfg.claude_model_live, cfg.my_name, prospect, transcript, previous,
                                     vocab=cfg.vocabulary)
            if not r.error:
                try:
                    (Path(d) / "recap_live.md").write_text(r.text, encoding="utf-8")
                except OSError:
                    pass
            self.bus.live_recap.emit(d, r.text, r.error or "")

        threading.Thread(target=work, daemon=True).start()

    def _on_live_recap(self, d: str, text: str, err: str):
        self.recap_busy = False
        if self.call_dir is None or str(self.call_dir) != d:
            return
        if err:
            self.st_recap.setText(f"Récap : {err}")
            return
        self.live_text = text
        sb = self.recap_view.verticalScrollBar()
        pos = sb.value()
        self._render_md(text)
        sb.setValue(pos)
        self.st_recap.setText(f"Récap : mis à jour à {datetime.now():%H:%M:%S}")

    # ---- boucle 100 ms
    def _tick(self):
        if self.recorder is not None and self.state == "recording":
            self.duration.setText(fmt_ts(self.recorder.duration_s))
            self.level.setValue(int(max(0, self.recorder.level_db + 60)))
            msg = "Audio : enregistrement en cours"
            if self.recorder.native_rate != 16000:
                msg += f" ({self.recorder.native_rate} Hz → 16 kHz)"
            if self.recorder.overflows:
                msg += f" · {self.recorder.overflows} saturation(s) du tampon"
            if self.recorder.error:
                msg = f"⚠ {self.recorder.error}"
            self.st_audio.setText(msg)
        elif self.state != "recording":
            self.level.setValue(0)

        for m in self.trans.poll():
            kind = m[0]
            if kind == "status":
                self.st_trans.setText(f"Transcription : {m[1]}")
            elif kind == "ready":
                self.trans.ready = True
                self.st_trans.setText(f"Transcription : prête ({m[1]})")
                if self.state == "recording" and self.trans.restarts:
                    # reprise après plantage : on repart de la position actuelle
                    self.trans.send(("reset", self.call_id, self.recorder.duration_s))
            elif kind == "seg":
                _, cid, start, end, text = m
                if cid == self.call_id and self.tlog is not None and self.state in ("recording", "finalizing"):
                    line = self.tlog.add(start, text)
                    self.transcript_view.appendPlainText(line)
                    self.last_line.setText(line)
                    self.last_line.setVisible(True)
            elif kind == "flushed":
                if self.state == "finalizing" and m[1] == self.call_id:
                    self._finish_call()
            elif kind == "fatal":
                self.st_trans.setText("Transcription en direct indisponible — l'audio est enregistré, "
                                      "transcription complète après l'appel.")
                with open(Path(self.cfg.resolved_calls_dir()) / "erreur_transcription.txt", "a", encoding="utf-8") as f:
                    f.write(f"{datetime.now()}\n{m[1]}\n\n")

        if self.trans.proc is not None and not self.trans.alive() and self.trans.proc.exitcode not in (None, 0):
            # plantage natif (CUDA…) : l'enregistrement continue ; on relance une fois ou deux
            self.trans.ready = False
            if self.trans.restarts < 2:
                self.trans.restarts += 1
                self.st_trans.setText("Transcription plantée — redémarrage (l'audio continue)…")
                self.trans.start()
            else:
                self.st_trans.setText("Transcription en direct arrêtée — l'audio continue, "
                                      "transcription complète après l'appel.")
                self.trans.proc = None

        if self.state == "finalizing" and (time.monotonic() > self.flush_deadline or not self.trans.alive()):
            self._finish_call()

    # ---- divers
    def copy_report(self):
        if self.compte_rendu:
            QApplication.clipboard().setText(self.compte_rendu)
            self.st_recap.setText("Compte-rendu copié dans le presse-papiers ✔")

    def copy_transcript(self):
        d = self.view_dir
        if d is None:
            return
        if self.state != "idle" and self.tlog is not None:
            text = self.tlog.text()
        else:
            diar = d / "transcript_diarise.md"
            brut = d / "transcript_brut.txt"
            text = ""
            for f in (diar, brut):
                try:
                    text = f.read_text(encoding="utf-8")
                except OSError:
                    continue
                if text.strip():
                    break
        if text.strip():
            QApplication.clipboard().setText(text)
            self.st_recap.setText("Transcription copiée dans le presse-papiers ✔")
        else:
            self.st_recap.setText("Pas encore de transcription à copier.")

    # ---- copilote
    def _copilot_font(self) -> int:
        return max(10, round(self.cfg.recap_font_pt * 0.65))

    def _intro_steps(self) -> list[tuple[str, str]]:
        return copilot_mod.intro_steps(copilot_mod.intro_text(self.cfg.intros, self.cfg.trame_active,
                                                              self.cfg.intro_script), self.cfg.my_name)

    def _refresh_intro(self):
        # avant l'appel, ou tant que l'intro est encore affichée : celle de la trame choisie
        if self.state != "recording" or self.copilot_panel.intro_active:
            self.copilot_panel.set_intro(self._intro_steps())

    def _start_copilot(self):
        self.copilot_cycle = 0
        self.copilot_sent_len = -1
        self.copilot_force = False
        self.copilot_items = copilot_mod.trame_items(self._trame_text())
        self.copilot_trame_name = self.cfg.trame_active
        self._write_trame()
        self.copilot_archive = {}
        self.copilot_panel.set_items(self.copilot_items)
        # nouvel appel : on repart de l'introduction (présentation, accord pour enregistrer, déroulé)
        self.copilot_panel.set_intro(self._intro_steps())
        self.copilot_offer = {}
        self.copilot_panel.set_offer({})
        self.copilot_panel.set_phase("decouverte")
        self.copilot_panel.reset_progress()
        if not self.cfg.copilot_enabled:
            return
        self.copilot_panel.status.setText("Copilote : premières suggestions…")
        self.copilot_timer.start(max(10, self.cfg.copilot_interval_s) * 1000)
        self._maybe_copilot(force=True)

    def _maybe_copilot(self, force: bool = False):
        if self.state != "recording" or not self.cfg.copilot_enabled or self.tlog is None:
            return
        if self.copilot_busy:
            self.copilot_force = self.copilot_force or force
            return
        transcript = self.tlog.text()
        if not force and len(transcript) - self.copilot_sent_len < 60:
            return
        self.copilot_busy = True
        self.copilot_force = False
        self.copilot_sent_len = len(transcript)
        self.copilot_cycle += 1
        d = str(self.call_dir)
        cfg = self.cfg
        prospect = self.prospect.text().strip()
        snapshot = [copilot_mod.Item(**vars(i)) for i in self.copilot_items]
        current_offer = self.copilot_offer.get("nom", "")
        phase = self.copilot_panel.phase
        trame_name = self.copilot_trame_name
        self.copilot_panel.refresh_btn.setEnabled(False)

        def work():
            data, err = copilot_mod.suggest(cfg.api_key(), cfg.claude_model_live, cfg.my_name, prospect,
                                            cfg.offer_context, cfg.vocabulary, snapshot, transcript,
                                            current_offer=current_offer, phase=phase,
                                            trame_name=trame_name)
            self.bus.copilot.emit(d, data, err or "")

        threading.Thread(target=work, daemon=True).start()

    def _on_copilot(self, d: str, data: dict, err: str):
        self.copilot_busy = False
        self.copilot_panel.refresh_btn.setEnabled(True)
        if self.call_dir is None or str(self.call_dir) != d:
            return
        if err:
            self.copilot_panel.status.setText(f"Copilote : {err}")
        else:
            # fusion avec l'état actuel : les cases cochées entre-temps par l’utilisateur sont conservées
            self.copilot_items = copilot_mod.merge(self.copilot_items, data.get("items", []), self.copilot_cycle)
            self.copilot_panel.set_progress(data.get("progression_decouverte", 0), data.get("manque_decouverte", ""))
            if data.get("offre"):
                self.copilot_offer = data["offre"]
                self.copilot_panel.set_offer(self.copilot_offer)
            self.copilot_panel.set_items(self.copilot_items)
            self.copilot_panel.status.setText(f"Copilote : mis à jour à {datetime.now():%H:%M:%S}")
            self._save_copilot(Path(d))
        if self.copilot_force:
            QTimer.singleShot(0, lambda: self._maybe_copilot(force=True))

    def _on_phase_changed(self, phase: str):
        # changement de phase : les suggestions de l'ancienne phase non traitées disparaissent, on redemande
        if self.call_dir is not None:
            self._save_copilot(self.call_dir)
        self.copilot_items = [i for i in self.copilot_items if i.kind == "trame" or i.checked]
        self.copilot_panel.set_items(self.copilot_items)
        self.copilot_panel.status.setText("Copilote : " + ("préparation de la proposition…" if phase == "proposition"
                                                          else "retour aux questions…"))
        self._maybe_copilot(force=True)

    def _on_copilot_toggled(self, item_id: str, checked: bool):
        for i in self.copilot_items:
            if i.id == item_id:
                i.manual = checked
        self.copilot_items = copilot_mod.sort_items(self.copilot_items)
        # reconstruit après le signal (on ne détruit pas la case pendant son propre clic)
        QTimer.singleShot(0, lambda: self.copilot_panel.set_items(self.copilot_items))
        if self.call_dir is not None:
            self._save_copilot(self.call_dir)
        if checked:
            # un point traité : on demande vite de nouvelles suggestions
            QTimer.singleShot(1500, lambda: self._maybe_copilot(force=True))

    def _on_copilot_dismissed(self, item_id: str):
        for i in self.copilot_items:
            if i.id == item_id:
                i.dismissed = True
        QTimer.singleShot(0, lambda: self.copilot_panel.set_items(self.copilot_items))
        if self.call_dir is not None:
            self._save_copilot(self.call_dir)

    def _save_copilot(self, d: Path):
        if not self.copilot_items:
            return
        for i in self.copilot_items:  # mémorise le dernier état de chaque suggestion, même retirée ensuite
            self.copilot_archive[i.id] = copilot_mod.Item(**vars(i))
        archive = sorted(self.copilot_archive.values(), key=lambda i: (i.kind != "trame", i.order))
        try:
            (d / "copilote.json").write_text(copilot_mod.to_json(self.copilot_items, self.copilot_offer,
                                                                 self.copilot_panel.phase, archive=archive),
                                             encoding="utf-8")
        except OSError:
            pass

    def open_folder(self):
        d = self.view_dir or self.cfg.resolved_calls_dir()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def restyle(self):
        """Applique le thème choisi (clair / sombre / Windows) sans redémarrer."""
        from .theme import apply_theme, resolve_dark

        apply_theme(QApplication.instance(), resolve_dark(self.cfg.theme))
        self._style_rec_btn(self.state == "recording")
        self._style_last_line()
        self._render_md(getattr(self, "_shown_md", "") or "")
        if self._debrief_md:
            self.debrief_view.setHtml(md_to_html(self._debrief_md, self._side_pt(), self._dark()))
        else:
            self._reset_debrief()
        p = self.copilot_panel
        p._pct, pct = 0, p._pct
        p.set_progress(pct, p.missing.text().replace("À découvrir encore : ", ""))
        p.set_offer(self.copilot_offer)
        p.set_items(self.copilot_items)
        self.history._show(self.history.current)
        self.level.setStyleSheet(self.level.styleSheet())

    def open_settings(self):
        dlg = SettingsDialog(self.cfg, self, recording=self.state != "idle")
        if dlg.exec() == QDialog.Accepted:
            old = asdict(self.cfg)
            self.cfg = dlg.apply()
            save_config(self.cfg)
            if old["theme"] != self.cfg.theme:
                self.restyle()
            self._apply_recap_font()
            self.copilot_panel.font_pt = self._copilot_font()
            self.copilot_panel.setVisible(self.cfg.copilot_enabled)
            self._fill_trame_combo()
            if self.state == "recording" and (old["trame_active"] != self.cfg.trame_active
                                              or old["trames"].get(self.cfg.trame_active)
                                              != self.cfg.trames.get(self.cfg.trame_active)):
                self._switch_trame()
            if (old["intro_script"], old["intros"], old["my_name"], old["trame_active"]) != (
                    self.cfg.intro_script, self.cfg.intros, self.cfg.my_name, self.cfg.trame_active):
                self._refresh_intro()
            self.copilot_panel.set_items(self.copilot_items)
            if self.state == "recording":
                if self.cfg.copilot_enabled:
                    self.copilot_timer.start(max(10, self.cfg.copilot_interval_s) * 1000)
                else:
                    self.copilot_timer.stop()
            live_keys = ("live_model", "live_device", "vocabulary")
            if any(old[k] != getattr(self.cfg, k) for k in live_keys) and self.state == "idle":
                self.trans.stop()
                self.trans = TranscriberClient(self.cfg)
                self.trans.start()
            else:
                self.trans.cfg = self.cfg

    # ---- appels interrompus (plantage, coupure de courant…)
    def _check_unfinished(self):
        self.pending = [d for d in unfinished_calls(self.cfg.resolved_calls_dir()) if d != self.call_dir]
        if self.pending:
            n = len(self.pending)
            self.retry_btn.setText(f"Finaliser {n} appel(s) interrompu(s)")
            self.retry_btn.setVisible(True)

    def _process_unfinished(self):
        self.retry_btn.setVisible(False)
        self._next_unfinished()

    def _next_unfinished(self):
        pending = getattr(self, "pending", None)
        if not pending or self.retry_btn.isVisible():
            return
        d = pending.pop(0)
        try:
            dur = repair_wav(d / "audio.wav")
            meta = self._read_meta(d)
            meta["duration_s"] = dur
            (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass
        if self.state == "idle":
            self.view_dir = d
            self.recap_title.setText(f"Reprise : {d.name}")
        self._start_postcall(d)

    def closeEvent(self, ev):
        if self.state == "recording":
            r = QMessageBox.question(self, "Appel en cours", "Un appel est en cours d'enregistrement. "
                                     "Arrêter et quitter ? (l'audio est conservé)")
            if r != QMessageBox.Yes:
                ev.ignore()
                return
            self.recorder.stop()
            if self.tlog:
                self.tlog.close()
        self.trans.stop()
        ev.accept()


def main():
    if os.name == "nt":
        # sans ça, Windows regroupe la fenêtre sous l'icône de pythonw.exe dans la barre des tâches
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SalesCallAgent.AppelsProspects")
        except Exception:  # noqa: BLE001
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("Appels prospects")
    from .config import load_config as _lc
    from .theme import apply_theme, resolve_dark

    apply_theme(app, resolve_dark(_lc().theme))
    if asset("icon.ico").exists():
        app.setWindowIcon(QIcon(str(asset("icon.ico"))))
    w = MainWindow()
    w.show()
    return app.exec()

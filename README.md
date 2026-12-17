# sales-call-agent : un copilote IA pour vos appels de vente

Application Windows qui enregistre vos appels de prospection, les transcrit en direct **sur votre PC**, et vous souffle pendant l'appel la phrase exacte à dire. À la fin, elle rédige le compte-rendu et un débrief de coaching.

- **L'audio ne quitte jamais votre ordinateur** : enregistrement, transcription (faster-whisper) et séparation des voix (WhisperX + pyannote) tournent en local.
- **Seul le texte** de la transcription est envoyé à l'API Claude, pour le récap, les suggestions et le débrief.
- Gratuit et open source (licence MIT). Vous payez uniquement votre usage de l'API Claude.

![Écran d'appel](docs/appel-clair.webp)

## Ce que fait l'application

| Pendant l'appel | Après l'appel |
|---|---|
| Transcription en direct, en français | Compte-rendu prêt à copier dans votre CRM |
| **Intro** à lire mot pour mot (présentation, accord pour l'enregistrement, temps disponible…) | **Débrief coaching** : note, points forts, phrases à travailler |
| **Copilote** : questions de découverte et relances, entre guillemets, classées par urgence | Bilan des questions abordées ou non |
| **Trames d'appel** : les étapes à couvrir, cochées automatiquement | Transcription haute qualité « Moi / Prospect » |
| Jauge de découverte, puis phase **Proposition** problème par problème | Historique de tous vos appels |

| Intro | Proposition | Trames |
|---|---|---|
| ![Intro](docs/intro-clair.webp) | ![Proposition](docs/proposition-clair.webp) | ![Trames](docs/trames-clair.webp) |

## Prérequis

- Windows 10 ou 11, environ 15 Go libres.
- Une carte NVIDIA est recommandée pour la transcription en direct (pilote récent, 570 ou plus pour les cartes RTX 50xx). Sans elle, l'application bascule sur le processeur avec un modèle plus léger, avec un peu plus de délai.
- Une **clé API Claude** : [console.anthropic.com](https://console.anthropic.com) > API Keys.
- Un **jeton Hugging Face** (gratuit) pour séparer les voix après l'appel.

## Installation pas à pas

1. **Téléchargez le code** : en haut de cette page, bouton vert **Code** > **Download ZIP**.
2. **Extrayez le zip** (clic droit > « Extraire tout… ») dans le dossier où vous voulez garder l'application, par exemple `C:\AppelsProspects`. Vos appels seront enregistrés dans son sous-dossier `appels\`.
3. Dans le dossier extrait, **double-cliquez sur `INSTALLER.bat`**. Si Windows affiche « Windows a protégé votre ordinateur », cliquez sur « Informations complémentaires » puis « Exécuter quand même ». Le script :
   - installe Python 3.11 si besoin, les dépendances et torch CUDA ;
   - crée `Appels Prospects.exe` et un raccourci sur le bureau ;
   - télécharge les modèles Whisper, pour que le premier appel démarre sans attente.

   Comptez 15 à 30 minutes. En cas d'erreur, le détail est dans `install_log.txt`.
4. Lancez **Appels Prospects** depuis le bureau, puis ouvrez **Réglages** :
   - **Votre prénom** : il étiquette vos répliques et s'insère dans l'intro (`{moi}`).
   - **Clé API Claude** : elle est stockée uniquement dans `%APPDATA%\EnregistreurAppels\config.json`. À défaut, l'application lit la variable d'environnement `ANTHROPIC_API_KEY`.
   - **Jeton Hugging Face** : créez un jeton *read* sur huggingface.co, puis acceptez les conditions d'utilisation de `pyannote/speaker-diarization-3.1`, `pyannote/segmentation-3.0` et `pyannote/speaker-diarization-community-1`.
   - **Échantillon de voix** : « Enregistrer mon échantillon (25 s) », seul dans la pièce. C'est ce qui permet de distinguer votre voix de celle du prospect.
   - **Micro** : celui qui est le plus proche du téléphone (en haut-parleur).

## Personnaliser le copilote

- **Réglages › Copilote › Mes offres** : décrivez vos offres, prix, arguments et réponses aux objections. Le copilote ne cite que ce qui est écrit ici.
- **Réglages › Trames** : créez une trame par type de prospect, avec ses étapes (une par champ, ↑ ↓ pour réordonner, Entrée pour en ajouter) et son **introduction** au format « Titre | phrase ». Une trame **Générale** est fournie : le copilote adapte ses questions au métier du prospect dès qu'il l'a compris.
- **Vocabulaire métier** : noms de produits, sigles, concurrents. Whisper les écrira correctement.

## Utilisation

1. Choisissez la trame, tapez le nom du prospect (facultatif : il est déduit de la conversation sinon).
2. **Enregistrer** ou **F9**. **Prévenez toujours votre interlocuteur que l'appel est enregistré** : l'intro par défaut le prévoit.
3. Lisez l'intro, puis suivez le copilote : phase Découverte, puis Proposition quand la jauge passe au vert.
4. **Arrêter** : un premier compte-rendu arrive en quelques secondes, puis la version haute qualité en 1 à 3 minutes.
5. **Copier le compte-rendu** et collez-le dans votre CRM.

Coût indicatif : environ 0,30 à 0,60 $ d'API Claude pour un appel de 30 minutes avec les réglages par défaut.

## Contenu d'un dossier d'appel

`appels\AAAA-MM-JJ_HHhMM_nom-prospect\` contient :

| Fichier | Contenu |
|---|---|
| `audio.wav` | 16 kHz mono, écrit en continu |
| `transcript_brut.txt` | transcription en direct, horodatée |
| `transcript_diarise.md` | transcription haute qualité « Moi / Prospect » |
| `recap_final.md` | compte-rendu final |
| `copilote.json` | état final du copilote |
| `debrief.md` | débrief coaching |
| `trame.txt` | trame utilisée pendant l'appel |

## L'audio n'est jamais perdu

- Un thread dédié écrit l'audio sur disque, avec un `fsync` toutes les 2 s : après un plantage, le fichier reste lisible.
- La transcription tourne dans un processus séparé : si elle plante, l'enregistrement continue.
- Au lancement suivant, les appels interrompus sont détectés et peuvent être finalisés en un clic.

## Dépannage

- **« Transcription : prête (small · CPU) »** : CUDA n'a pas démarré. Mettez à jour le pilote NVIDIA puis relancez `INSTALLER.bat`. Le détail est dans `appels\erreur_transcription.txt`.
- **Séparation des voix en échec** : lisez `postcall_log.txt` dans le dossier de l'appel. La cause est presque toujours un jeton Hugging Face absent ou des conditions pyannote non acceptées.
- **Antivirus qui bloque `Appels Prospects.exe`** : faites pointer le raccourci sur `.venv\Scripts\pythonw.exe` avec l'argument `-m enregistreur`, dans le dossier de l'application.
- **Mode développeur** (avec console) : `.venv\Scripts\python.exe -m enregistreur`.

## Tests

```
.venv\Scripts\python.exe -m pip install pytest
.venv\Scripts\python.exe -m pytest tests
```

## Légalité

Enregistrer un appel est autorisé à condition d'en informer votre interlocuteur. L'application vous le rappelle à chaque enregistrement. Vous restez responsable de l'usage que vous en faites.

## Installation accompagnée

Vous préférez qu'on l'installe et qu'on configure vos offres et vos trames pour votre équipe ? Voir [2ndbrain.fr/copilote-appel](https://2ndbrain.fr/copilote-appel/).

## Licence

MIT, voir [LICENSE](LICENSE).

# Installation de l'enregistreur d'appels prospects (Windows 10/11, GPU NVIDIA).
# Le plus simple : double-clic sur INSTALLER.bat (dans le même dossier).
# La fenêtre reste ouverte à la fin ; tout est aussi écrit dans install_log.txt.

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Log = Join-Path $Root "install_log.txt"
try { Start-Transcript -Path $Log -Force | Out-Null } catch {}

function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Fail($msg) { throw $msg }

# Lance une commande externe et s'arrête si elle échoue (code de sortie ≠ 0).
function Run([string]$exe, [string[]]$argv, [string]$what) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { Fail "$what a échoué (code $LASTEXITCODE). Détails ci-dessus et dans install_log.txt." }
}

function Refresh-Path {
    $m = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $u = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$m;$u"
}

# Cherche un python.exe 3.11 ou 3.12 (versions les plus sûres pour WhisperX / torch).
function Find-Python {
    $cands = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in "3.11", "3.12") {
            $p = (& py "-$v" -c "import sys; print(sys.executable)" 2>$null)
            if ($LASTEXITCODE -eq 0 -and $p) { $cands += $p.Trim() }
        }
    }
    foreach ($v in "311", "312") {
        $cands += "$env:LOCALAPPDATA\Programs\Python\Python$v\python.exe"
        $cands += "$env:ProgramFiles\Python$v\python.exe"
    }
    foreach ($c in $cands) { if ($c -and (Test-Path $c)) { return $c } }
    return $null
}

$ok = $false
try {
    Set-Location $Root
    Write-Host "Dossier d'installation : $Root"

    # 0. Le zip doit avoir été extrait (sinon les autres fichiers sont introuvables)
    foreach ($f in "requirements.txt", "enregistreur\__main__.py", "assets\icon.ico", "launcher.py") {
        if (-not (Test-Path (Join-Path $Root $f))) {
            Fail ("Fichier introuvable : $f`n" +
                  "As-tu bien EXTRAIT le zip ? (clic droit sur le zip > « Extraire tout… », " +
                  "puis lance INSTALLER.bat depuis le dossier extrait, pas depuis l'intérieur du zip.)")
        }
    }

    # 1. Python
    Step "Recherche de Python 3.11"
    $Base = Find-Python
    if (-not $Base) {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            Fail ("Python 3.11 n'est pas installé et winget est indisponible.`n" +
                  "Installe Python 3.11 depuis https://www.python.org/downloads/release/python-3119/ " +
                  "(« Windows installer 64-bit », coche « Add python.exe to PATH »), puis relance INSTALLER.bat.")
        }
        Write-Host "Python 3.11 absent : installation via winget (accepte la fenêtre Windows si elle apparaît)…"
        & winget install -e --id Python.Python.3.11 --scope user --accept-package-agreements --accept-source-agreements
        Refresh-Path
        $Base = Find-Python
        if (-not $Base) { Fail "Python a été installé mais reste introuvable. Ferme cette fenêtre et relance INSTALLER.bat." }
    }
    Write-Host "Python utilisé : $Base"

    # 2. Environnement virtuel
    $Py = Join-Path $Root ".venv\Scripts\python.exe"
    if (-not (Test-Path $Py)) {
        Step "Création de l'environnement .venv"
        Run $Base @("-m", "venv", (Join-Path $Root ".venv")) "La création de l'environnement Python"
    }
    Run $Py @("-m", "pip", "install", "--upgrade", "pip", "wheel") "La mise à jour de pip"

    # 3. Dépendances
    Step "Installation des dépendances (plusieurs Go, 10 à 20 min)"
    Run $Py @("-m", "pip", "install", "-r", (Join-Path $Root "requirements.txt")) "L'installation des dépendances"

    # 4. torch compilé pour CUDA 12.8 (obligatoire pour les RTX 50xx)
    Step "Installation de torch CUDA 12.8 (RTX 5070)"
    $tv = (& $Py -c "import torch; print(torch.__version__.split('+')[0])").Trim()
    $tav = (& $Py -c "import torchaudio; print(torchaudio.__version__.split('+')[0])").Trim()
    Run $Py @("-m", "pip", "install", "--force-reinstall", "--no-deps", "torch==$tv", "torchaudio==$tav",
              "--index-url", "https://download.pytorch.org/whl/cu128") "L'installation de torch CUDA"
    & $Py -c "import torch; ok=torch.cuda.is_available(); print('GPU vu par torch :', ok, torch.cuda.get_device_name(0) if ok else '(non)')"

    # 5. Lanceur .exe avec icône (facultatif : en cas d'échec, le raccourci lance Python directement)
    Step "Construction du lanceur « Appels Prospects.exe »"
    $Exe = Join-Path $Root "Appels Prospects.exe"
    & $Py -m pip install pyinstaller
    & $Py -m PyInstaller --onefile --noconsole --clean --name "Appels Prospects" `
        --icon (Join-Path $Root "assets\icon.ico") --distpath $Root `
        --workpath (Join-Path $Root "build") --specpath (Join-Path $Root "build") (Join-Path $Root "launcher.py")
    if (-not (Test-Path $Exe)) { Write-Host "Lanceur .exe non créé : le raccourci lancera Python directement." -ForegroundColor Yellow }

    # 6. Raccourci sur le bureau
    Step "Création du raccourci sur le bureau"
    $Desktop = [Environment]::GetFolderPath("Desktop")
    $Wsh = New-Object -ComObject WScript.Shell
    $Lnk = $Wsh.CreateShortcut((Join-Path $Desktop "Appels Prospects.lnk"))
    if (Test-Path $Exe) {
        $Lnk.TargetPath = $Exe
    } else {
        $Lnk.TargetPath = Join-Path $Root ".venv\Scripts\pythonw.exe"
        $Lnk.Arguments = "-m enregistreur"
    }
    $Lnk.WorkingDirectory = $Root
    $Lnk.IconLocation = Join-Path $Root "assets\icon.ico"
    $Lnk.Description = "Enregistreur d'appels prospects"
    $Lnk.Save()

    # 7. Modèles (une fois) pour un premier lancement immédiat
    Step "Téléchargement des modèles Whisper (≈ 5 Go)"
    & $Py -m enregistreur --download-models
    if ($LASTEXITCODE -ne 0) { Write-Host "Téléchargement incomplet : il se terminera au premier lancement." -ForegroundColor Yellow }

    $ok = $true
    Write-Host "`nInstallation terminée. Double-clique sur « Appels Prospects » sur le bureau." -ForegroundColor Green
    Write-Host "Au premier lancement, ouvre Réglages : clé API Claude, jeton Hugging Face, échantillon de voix."
}
catch {
    Write-Host "`n*** ERREUR ***" -ForegroundColor Red
    Write-Host $_.Exception.Message -ForegroundColor Red
    Write-Host "`nLe détail complet est dans : $Log"
}
finally {
    try { Stop-Transcript | Out-Null } catch {}
    Write-Host ""
    Read-Host "Appuie sur Entrée pour fermer cette fenêtre"
}

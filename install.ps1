<#
Short Drama Pipeline - one-click installer (Windows, NVIDIA >= 12GB VRAM)

Usage:
  powershell -ExecutionPolicy Bypass -File install.ps1 [-InstallDir E:\ShortDramaAI]
  powershell -ExecutionPolicy Bypass -File install.ps1 -UseExisting E:\ComfyUI-0.50.0
  powershell -ExecutionPolicy Bypass -File install.ps1 -DryRun
  powershell -ExecutionPolicy Bypass -File install.ps1 -SkipModels

Parameters:
  -InstallDir   Where ComfyUI / InfiniteTalk / ffmpeg are installed.
                Default E:\ShortDramaAI (models are tens of GB, keep off C:).
  -UseExisting  Path to an existing ComfyUI folder (the one containing
                main.py). Clone and venv creation are skipped; model files
                already present at exact size are skipped. If a sibling
                "InfiniteTalk" folder exists next to it, meitu models are
                looked up there too.
  -SkipModels   Install code only, do not download model weights.
  -DryRun       Print the plan and check results, download/write nothing.
  -PipIndex     PyPI mirror for pip. Default Aliyun mirror (fast in CN).
                Pass https://pypi.org/simple for the official index.
  -TorchIndex   PyTorch wheel index. Default cu128 build from
                download.pytorch.org.
  -HfEndpoint   Hugging Face endpoint used for model downloads.
                Default https://hf-mirror.com. Pass https://huggingface.co
                for the official site.
  -GithubProxy  GitHub proxy prefix tried after direct clone fails.
                Default "https://gh-proxy.com/". Pass "none" to disable.
  -TorchFindLinks Domestic PyTorch wheel mirror tried first.
                Default Aliyun pytorch-wheels cu128; official index is fallback.
                Default empty = clone github.com directly.

Notes:
  - All output is plain English ASCII on purpose: Windows PowerShell 5.1
    misreads UTF-8 scripts without BOM under a GBK console. See the
    Chinese manual (the .md file next to this script) for guidance.
  - Downloads use curl.exe with resume (-C -). Re-running the installer
    is safe: finished files are skipped by exact byte size.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "E:\ShortDramaAI",
    [string]$UseExisting = "",
    [string[]]$ExtraModelRoots = @(),
    [switch]$SkipModels,
    [switch]$DryRun,
    [string]$PipIndex = "https://mirrors.aliyun.com/pypi/simple/",
    [string]$TorchIndex = "https://download.pytorch.org/whl/cu128",
    [string]$TorchFindLinks = "https://mirrors.aliyun.com/pytorch-wheels/cu128/",
    [string]$HfEndpoint = "https://hf-mirror.com",
    [string]$GithubProxy = "https://gh-proxy.com/"
)

$ErrorActionPreference = "Continue"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script:Failures = @()
$script:Warnings = @()

function Write-Step($msg) { Write-Host ""; Write-Host "== $msg" -ForegroundColor Cyan }
function Write-Info($msg) { Write-Host "   $msg" }
function Write-Warn2($msg) { Write-Host "   [WARN] $msg" -ForegroundColor Yellow; $script:Warnings += $msg }
function Write-Fail($msg) { Write-Host "   [FAIL] $msg" -ForegroundColor Red; $script:Failures += $msg }
function Write-Plan($msg) { if ($DryRun) { Write-Host "   [DRY-RUN] would: $msg" } }

function Test-Command($name) {
    $c = Get-Command $name -ErrorAction SilentlyContinue
    return ($null -ne $c)
}

function Invoke-Checked($file, $arguments, $what) {
    Write-Info "> $file $($arguments -join ' ')"
    if ($DryRun) { Write-Plan $what; return $true }
    & $file @arguments
    if ($LASTEXITCODE -ne 0) {
        Write-Fail "$what failed (exit code $LASTEXITCODE)."
        return $false
    }
    return $true
}

function Clone-Repo($repoUrl, $dest, $what) {
    # Domestic-first: try GitHub direct, then the GitHub proxy prefix.
    # A user-supplied -GithubProxy "" means direct only is NOT assumed;
    # pass -GithubProxy "none" to disable the proxy fallback.
    $candidates = @($repoUrl)
    if ($GithubProxy -and $GithubProxy -ne "none") {
        $candidates = @($repoUrl, ($GithubProxy + $repoUrl))
    }
    foreach ($repo in $candidates) {
        if ($DryRun) { Write-Plan "git clone --depth 1 $repo $dest"; return $true }
        Write-Info "> git clone --depth 1 $repo $dest"
        & git clone --depth 1 $repo $dest
        if ($LASTEXITCODE -eq 0) { return $true }
        Write-Warn2 "$what clone failed from $repo; trying next source if any."
        if (Test-Path $dest) { Remove-Item -Recurse -Force $dest -ErrorAction SilentlyContinue }
    }
    Write-Fail "$what clone failed from all sources. Check network, or re-run with -GithubProxy <prefix>."
    return $false
}

# ---------------------------------------------------------------- checks
Write-Step "Environment checks"

# GPU
$gpuOk = $false
if (Test-Command "nvidia-smi") {
    $gpuLine = (& nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
    if ($gpuLine) {
        $parts = $gpuLine -split ","
        $gpuName = $parts[0].Trim()
        $vramMiB = 0
        [void][int]::TryParse($parts[1].Trim(), [ref]$vramMiB)
        Write-Info "GPU: $gpuName, VRAM $vramMiB MiB"
        if ($vramMiB -ge 11000) { $gpuOk = $true }
        else {
            Write-Fail "VRAM $vramMiB MiB is below the 12GB requirement. The H3 / InfiniteTalk models will not fit."
        }
    } else {
        Write-Fail "nvidia-smi ran but returned no GPU. Check the NVIDIA driver."
    }
} else {
    Write-Fail "nvidia-smi not found. An NVIDIA GPU with a current driver is required (12GB VRAM or more)."
}
if (-not $gpuOk -and -not $DryRun) {
    Write-Host ""
    Write-Host "Aborting: GPU requirement not met. Fix the driver/GPU first, then re-run install.bat."
    exit 1
}

# Disk space on the install drive
$driveRoot = [System.IO.Path]::GetPathRoot($InstallDir)
try {
    $drive = New-Object System.IO.DriveInfo($driveRoot)
    $freeGB = [math]::Round($drive.AvailableFreeSpace / 1GB, 1)
    Write-Info "Free space on $driveRoot : $freeGB GB"
    if ($freeGB -lt 100) {
        Write-Warn2 "Less than 100GB free on $driveRoot. A fresh install downloads about 88GB of models plus 8-12GB of Python/PyTorch. Free up space or pick another drive with -InstallDir."
    }
} catch {
    Write-Warn2 "Could not check free space on $driveRoot ($($_.Exception.Message))."
}

# Python >= 3.10
$pythonExe = $null
foreach ($cand in @("python", "py")) {
    if (Test-Command $cand) {
        $ver = (& $cand --version 2>&1 | Select-Object -First 1)
        if ($ver -match "(\d+)\.(\d+)") {
            $maj = [int]$Matches[1]; $min = [int]$Matches[2]
            if ($maj -gt 3 -or ($maj -eq 3 -and $min -ge 10)) {
                $pythonExe = (Get-Command $cand).Source
                Write-Info "Python: $ver ($pythonExe)"
                break
            } else {
                Write-Warn2 "$cand is $ver, need Python 3.10 or newer."
            }
        }
    }
}
if (-not $pythonExe) {
    if (Test-Command "winget") {
        Write-Info "Python 3.10+ not found. Trying winget install Python.Python.3.12 ..."
        if (Invoke-Checked "winget" @("install", "--id", "Python.Python.3.12", "-e", "--accept-source-agreements", "--accept-package-agreements") "winget Python install") {
            Write-Warn2 "Python was installed by winget. Close this window, open a new one and re-run install.bat so PATH is refreshed."
        }
    } else {
        Write-Fail "Python 3.10+ not found and winget is unavailable. Install Python from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then re-run."
    }
    if (-not $DryRun) { exit 1 }
}

# git
if (Test-Command "git") {
    Write-Info "git: $(& git --version)"
} else {
    if (Test-Command "winget") {
        Write-Info "git not found. Trying winget install Git.Git ..."
        if (Invoke-Checked "winget" @("install", "--id", "Git.Git", "-e", "--accept-source-agreements", "--accept-package-agreements") "winget Git install") {
            Write-Warn2 "Git was installed by winget. Close this window, open a new one and re-run install.bat so PATH is refreshed."
        }
    } else {
        Write-Fail "git not found and winget is unavailable. Install Git from https://git-scm.com/download/win , then re-run."
    }
    if (-not $DryRun) { exit 1 }
}

# curl.exe (ships with Windows 10 1803+)
if (-not (Test-Command "curl.exe")) {
    Write-Fail "curl.exe not found. It ships with Windows 10/11; if missing, update Windows or install curl and put it on PATH."
    if (-not $DryRun) { exit 1 }
}

# ---------------------------------------------------------------- layout
if ($UseExisting) {
    $ComfyDir = $UseExisting.TrimEnd("\")
    if (-not (Test-Path (Join-Path $ComfyDir "main.py"))) {
        Write-Fail "-UseExisting '$ComfyDir' does not look like a ComfyUI folder (main.py missing)."
        if (-not $DryRun) { exit 1 }
    }
    $siblingMeitu = Join-Path (Split-Path -Parent $ComfyDir) "InfiniteTalk"
    if (Test-Path $siblingMeitu) { $MeituDir = $siblingMeitu }
    else { $MeituDir = Join-Path $InstallDir "InfiniteTalk" }
    Write-Info "Existing-environment mode: ComfyUI = $ComfyDir"
    Write-Info "InfiniteTalk (meitu) dir: $MeituDir"
} else {
    $ComfyDir = Join-Path $InstallDir "ComfyUI"
    $MeituDir = Join-Path $InstallDir "InfiniteTalk"
    Write-Info "Install dir: $InstallDir"
    Write-Info "ComfyUI: $ComfyDir ; InfiniteTalk (meitu): $MeituDir"
}

# ---------------------------------------------------------------- ffmpeg
Write-Step "ffmpeg"
$ffmpegExe = $null; $ffprobeExe = $null
if (Test-Command "ffmpeg") {
    $ffmpegExe = (Get-Command "ffmpeg").Source
    if (Test-Command "ffprobe") { $ffprobeExe = (Get-Command "ffprobe").Source }
    Write-Info "Found on PATH: $ffmpegExe"
} else {
    $ffDir = Join-Path $InstallDir "ffmpeg"
    $existing = Get-ChildItem -Path $ffDir -Filter "ffmpeg.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($existing) {
        $ffmpegExe = $existing.FullName
        $ffprobeExe = Join-Path $existing.DirectoryName "ffprobe.exe"
        Write-Info "Found previous download: $ffmpegExe"
    } else {
        # gyan.dev release essentials build (verified reachable 2026-12-29;
        # BtbN GitHub build is the documented fallback in the manual).
        $ffZipUrl = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
        $ffZip = Join-Path $InstallDir "ffmpeg-release-essentials.zip"
        Write-Info "ffmpeg not found. Downloading $ffZipUrl"
        if ($DryRun) {
            Write-Plan "download ffmpeg zip to $ffZip and extract to $ffDir"
            $ffmpegExe = Join-Path $ffDir "bin\ffmpeg.exe"
            $ffprobeExe = Join-Path $ffDir "bin\ffprobe.exe"
        } else {
            if (-not (Test-Path $InstallDir)) { New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null }
            & curl.exe -L --retry 3 --retry-delay 5 -o $ffZip $ffZipUrl
            if ($LASTEXITCODE -ne 0 -or -not (Test-Path $ffZip) -or (Get-Item $ffZip).Length -lt 10000000) {
                $ffFallback = "https://gh-proxy.com/https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
                Write-Warn2 "ffmpeg from gyan.dev failed; trying fallback $ffFallback"
                & curl.exe -L --retry 3 --retry-delay 5 -o $ffZip $ffFallback
            }
            if ($LASTEXITCODE -eq 0 -and (Test-Path $ffZip)) {
                Expand-Archive -Path $ffZip -DestinationPath $ffDir -Force
                $found = Get-ChildItem -Path $ffDir -Filter "ffmpeg.exe" -Recurse | Select-Object -First 1
                if ($found) {
                    $ffmpegExe = $found.FullName
                    $ffprobeExe = Join-Path $found.DirectoryName "ffprobe.exe"
                    Write-Info "ffmpeg installed: $ffmpegExe"
                } else {
                    Write-Fail "ffmpeg zip extracted but ffmpeg.exe not found under $ffDir."
                }
            } else {
                Write-Fail "ffmpeg download failed. Download manually from https://www.gyan.dev/ffmpeg/builds/ (release essentials) or https://github.com/BtbN/FFmpeg-Builds/releases , extract, and put ffmpeg.exe/ffprobe.exe on PATH or set their paths in config.json."
            }
        }
    }
}
if (-not $ffprobeExe) { $ffprobeExe = "ffprobe" }
if (-not $ffmpegExe) { $ffmpegExe = "ffmpeg" }

# ---------------------------------------------------------------- ComfyUI
Write-Step "ComfyUI"
$venvPython = Join-Path $ComfyDir "venv\Scripts\python.exe"
if ($UseExisting) {
    Write-Info "Skipping clone (existing environment)."
    # Reference-desktop layout: code in E:\ComfyUI-x, venv under
    # BaiduNetdiskDownload\ComfyUI\.venv - probe the known candidates.
    $venvCandidates = @(
        (Join-Path $ComfyDir "venv\Scripts\python.exe"),
        (Join-Path $ComfyDir ".venv\Scripts\python.exe"),
        (Join-Path (Split-Path -Parent $ComfyDir) "BaiduNetdiskDownload\ComfyUI\.venv\Scripts\python.exe")
    )
    $foundVenv = $venvCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($foundVenv) {
        $venvPython = $foundVenv
        Write-Info "Existing venv: $venvPython"
    } else {
        Write-Warn2 "No venv found in existing ComfyUI. start.bat will fall back to the system Python; if your ComfyUI uses another environment, edit paths.bat after install."
        $venvPython = $pythonExe
    }
} else {
    if (Test-Path (Join-Path $ComfyDir "main.py")) {
        Write-Info "ComfyUI already present at $ComfyDir, skipping clone."
    } else {
        if (-not (Test-Path $InstallDir)) {
            if ($DryRun) { Write-Plan "create $InstallDir" }
            else { New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null }
        }
        [void](Clone-Repo "https://github.com/Comfy-Org/ComfyUI" $ComfyDir "ComfyUI")
    }
    if (Test-Path $venvPython) {
        Write-Info "venv already present: $venvPython"
    } else {
        [void](Invoke-Checked $pythonExe @("-m", "venv", (Join-Path $ComfyDir "venv")) "create venv")
    }
    if (-not $DryRun -and (Test-Path $venvPython)) {
        Write-Info "Installing PyTorch (cu128), domestic mirror first ($TorchFindLinks), official index as fallback - this is several GB ..."
        [void](Invoke-Checked $venvPython @("-m", "pip", "install", "--upgrade", "pip", "-i", $PipIndex) "pip upgrade")
        & $venvPython -m pip install torch torchvision torchaudio -i $PipIndex -f $TorchFindLinks
        if ($LASTEXITCODE -ne 0) {
            Write-Warn2 "PyTorch from domestic mirror failed; falling back to $TorchIndex"
            [void](Invoke-Checked $venvPython @("-m", "pip", "install", "torch", "torchvision", "torchaudio", "--index-url", $TorchIndex) "PyTorch install (official index)")
        }
        $req = Join-Path $ComfyDir "requirements.txt"
        if (Test-Path $req) {
            [void](Invoke-Checked $venvPython @("-m", "pip", "install", "-r", $req, "-i", $PipIndex) "ComfyUI requirements")
        }
    } elseif ($DryRun) {
        Write-Plan "pip install torch/torchvision/torchaudio from $TorchFindLinks (fallback $TorchIndex) and ComfyUI requirements from $PipIndex"
    }
}

# ---------------------------------------------------------------- manifest
$manifestPath = Join-Path $ScriptDir "models.json"
if (-not (Test-Path $manifestPath)) {
    Write-Fail "models.json not found next to install.ps1 ($manifestPath)."
    exit 1
}
$manifest = Get-Content -Raw -Encoding UTF8 $manifestPath | ConvertFrom-Json

# ---------------------------------------------------------------- nodes
Write-Step "Custom nodes"
$nodesDir = Join-Path $ComfyDir "custom_nodes"
foreach ($node in $manifest.nodes) {
    $dest = Join-Path $nodesDir $node.dir
    if (Test-Path $dest) {
        Write-Info "[skip] $($node.name) already present."
        continue
    }
    if ($node.status -ne "verified") {
        Write-Warn2 "[skip] $($node.name) is marked unverified in models.json; not cloning. $($node.notes)"
        continue
    }
    $ok = Clone-Repo $node.repo $dest $node.name
    if ($ok -and -not $DryRun) {
        $req = Join-Path $dest "requirements.txt"
        if ((Test-Path $req) -and (Test-Path $venvPython)) {
            Write-Info "Installing requirements for $($node.name) ..."
            & $venvPython -m pip install -r $req -i $PipIndex
            if ($LASTEXITCODE -ne 0) {
                Write-Warn2 "Requirements for $($node.name) failed; the node may still load. Re-run installer or install manually."
            }
        }
    }
}

# ---------------------------------------------------------------- models
Write-Step "Models"
if ($SkipModels) {
    Write-Info "-SkipModels set: not downloading model weights."
} else {
    $totalGB = 0
    foreach ($m in $manifest.models) { $totalGB += [double]$m.size_gb }
    Write-Info ("Manifest total: {0:N2} GB across {1} files. Files already present at exact size are skipped." -f $totalGB, $manifest.models.Count)
}

$modelRoots = @((Join-Path $ComfyDir "models"))
foreach ($r in $ExtraModelRoots) { if ($r) { $modelRoots += $r } }
# Reference-desktop layout: code in E:\ComfyUI-x, models under BaiduNetdiskDownload\ComfyUI\models
$autoRoot = Join-Path (Split-Path -Parent $ComfyDir) "BaiduNetdiskDownload\ComfyUI\models"
if (Test-Path $autoRoot) { $modelRoots += $autoRoot; Write-Info "Extra existing model root detected: $autoRoot" }
$meituModelsRoot = Join-Path $MeituDir "models"
if ($meituModelsRoot -ne $modelRoots[0]) { $modelRoots += $meituModelsRoot }

foreach ($m in $manifest.models) {
    # target_dir is like models/diffusion_models, relative to the component root
    $relDir = $m.target_dir -replace "^models/", ""
    $relPath = Join-Path ($relDir -replace "/", "\") ($m.file -replace "/", "\")
    if ($m.component -eq "meitu") { $destRoot = $meituModelsRoot }
    else { $destRoot = Join-Path $ComfyDir "models" }
    $dest = Join-Path $destRoot $relPath

    # already present anywhere (existing-environment mode)?
    $foundAt = $null
    foreach ($root in $modelRoots) {
        $cand = Join-Path $root $relPath
        if (Test-Path $cand) {
            $len = (Get-Item $cand).Length
            if ($m.size_bytes -and $len -eq [int64]$m.size_bytes) { $foundAt = $cand; break }
        }
    }
    if ($foundAt) {
        Write-Info "[skip] $($m.file) already present at exact size: $foundAt"
        continue
    }
    if ($SkipModels) {
        Write-Warn2 "[missing] $($m.file) ($($m.size_gb) GB) not downloaded (-SkipModels)."
        continue
    }
    if ($m.status -ne "verified") {
        Write-Warn2 "[skip] $($m.file) is marked unverified in models.json; not downloading. $($m.notes)"
        continue
    }

    $urls = @($m.url) + @($m.mirrors)
    $done = $false
    foreach ($u in $urls) {
        $dlUrl = $u -replace "^https://huggingface\.co", $HfEndpoint
        Write-Info "Downloading $($m.file) ($($m.size_gb) GB)"
        Write-Info "  from $dlUrl"
        Write-Info "  to   $dest"
        if ($DryRun) { Write-Plan "curl.exe -L -C - -o `"$dest`" $dlUrl"; $done = $true; break }
        $destDir = Split-Path -Parent $dest
        if (-not (Test-Path $destDir)) { New-Item -ItemType Directory -Force -Path $destDir | Out-Null }
        # If an oversized partial exists, resume would corrupt; restart it.
        if ((Test-Path $dest) -and $m.size_bytes -and ((Get-Item $dest).Length -gt [int64]$m.size_bytes)) {
            Write-Warn2 "Existing partial is larger than expected size; deleting and restarting this file."
            Remove-Item $dest -Force
        }
        & curl.exe -L -C - --retry 5 --retry-delay 15 --connect-timeout 30 -o $dest $dlUrl
        if ((Test-Path $dest) -and $m.size_bytes -and ((Get-Item $dest).Length -eq [int64]$m.size_bytes)) {
            Write-Info "  done, size verified."
            $done = $true; break
        } elseif ((Test-Path $dest) -and -not $m.size_bytes) {
            Write-Info "  done (no exact size in manifest to verify)."
            $done = $true; break
        } else {
            $have = 0
            if (Test-Path $dest) { $have = (Get-Item $dest).Length }
            Write-Warn2 "  incomplete: have $have bytes, expected $($m.size_bytes). Trying next mirror if any; re-running the installer resumes this file."
        }
    }
    if (-not $done -and -not $DryRun) {
        Write-Fail "Model download incomplete: $($m.file). Re-run install.bat to resume."
    }
}

# Meitu second instance finds its models through extra_model_paths.yaml
$extraPaths = Join-Path $ScriptDir "extra_model_paths.yaml"
if ($DryRun) {
    Write-Plan "write $extraPaths pointing at $MeituDir"
} else {
    $yaml = @"
short_drama_meitu:
  base_path: $MeituDir
  diffusion_models: models/diffusion_models
  text_encoders: models/text_encoders
  vae: models/vae
  loras: models/loras
  model_patches: models/model_patches
  audio_encoders: models/audio_encoders
"@
    # Reference-desktop layout: main models live under
    # BaiduNetdiskDownload\ComfyUI\models, not next to the code.
    $baiduBase = Join-Path (Split-Path -Parent $ComfyDir) "BaiduNetdiskDownload\ComfyUI"
    if (Test-Path (Join-Path $baiduBase "models")) {
        $yaml += @"

short_drama_main:
  base_path: $baiduBase
  diffusion_models: models/diffusion_models
  text_encoders: models/text_encoders
  vae: models/vae
  loras: models/loras
  latent_upscale_models: models/latent_upscale_models
  checkpoints: models/checkpoints
  clip: models/clip
  clip_vision: models/clip_vision
  controlnet: models/controlnet
  embeddings: models/embeddings
  upscale_models: models/upscale_models
  audio_encoders: models/audio_encoders
  model_patches: models/model_patches
"@
        Write-Info "extra_model_paths.yaml also points at $baiduBase"
    }
    Set-Content -Path $extraPaths -Value $yaml -Encoding ASCII
    Write-Info "Wrote $extraPaths"
}

# ---------------------------------------------------------------- config
Write-Step "config.json"
$examplePath = Join-Path $ScriptDir "config.example.json"
$configPath = Join-Path $ScriptDir "config.json"
if ($DryRun) {
    Write-Plan "generate $configPath from config.example.json (comfy_dir=$ComfyDir, meitu_dir=$MeituDir, ffmpeg=$ffmpegExe)"
} else {
    $cfg = Get-Content -Raw -Encoding UTF8 $examplePath | ConvertFrom-Json
    # preserve an api_key the user already filled in
    if (Test-Path $configPath) {
        try {
            $old = Get-Content -Raw -Encoding UTF8 $configPath | ConvertFrom-Json
            if ($old.llm.api_key) {
                $cfg.llm.api_key = $old.llm.api_key
                Write-Info "Preserved existing llm.api_key from previous config.json."
            }
        } catch { Write-Warn2 "Existing config.json could not be parsed; it will be regenerated." }
    }
    $cfg.comfy_dir = $ComfyDir
    $cfg.meitu_dir = $MeituDir
    $cfg.ffmpeg = $ffmpegExe
    $cfg.ffprobe = $ffprobeExe
    $json = $cfg | ConvertTo-Json -Depth 5
    # UTF-8 without BOM so Python json.load reads it cleanly
    [System.IO.File]::WriteAllText($configPath, $json, (New-Object System.Text.UTF8Encoding($false)))
    Write-Info "Wrote $configPath"
    if (-not $cfg.llm.api_key) {
        Write-Warn2 "llm.api_key is empty. Fill in your DeepSeek (or Volcengine Ark) API key in config.json before first use - see the manual."
    }
}

# paths.bat for start.bat (plain ASCII, CRLF)
$pathsBat = Join-Path $ScriptDir "paths.bat"
if ($DryRun) {
    Write-Plan "write $pathsBat (COMFY_DIR, MEITU_DIR, COMFY_PYTHON, EXTRA_PATHS)"
} else {
    $lines = @(
        "@echo off",
        "rem Generated by install.ps1 - edit if you move folders.",
        "set `"COMFY_DIR=$ComfyDir`"",
        "set `"MEITU_DIR=$MeituDir`"",
        "set `"COMFY_PYTHON=$venvPython`"",
        "set `"EXTRA_PATHS=$extraPaths`""
    )
    [System.IO.File]::WriteAllText($pathsBat, ($lines -join "`r`n") + "`r`n", (New-Object System.Text.ASCIIEncoding))
    Write-Info "Wrote $pathsBat"
}

# ---------------------------------------------------------------- auto dubbing (TTS)
Write-Step "Auto dubbing (edge-tts, free, no API key)"
if ($DryRun) {
    Write-Plan "pip install edge-tts into $pythonExe (auto dubbing for dialogue shots)"
} else {
    & $pythonExe -m pip install edge-tts -i $PipIndex
    if ($LASTEXITCODE -eq 0) {
        Write-Info "edge-tts installed: dialogue shots get auto dubbing when no audio file is supplied."
    } else {
        Write-Warn2 "edge-tts install failed; auto dubbing unavailable until you run: python -m pip install edge-tts"
    }
}

# ---------------------------------------------------------------- self-check
Write-Step "Self-check (no GPU work)"
if ($DryRun) {
    Write-Plan "run ffmpeg -version and python -m pipeline.webui --check (import fallback)"
} else {
    if (Test-Command $ffmpegExe) {
        $fv = (& $ffmpegExe -version 2>&1 | Select-Object -First 1)
        Write-Info "ffmpeg: $fv"
    } else {
        Write-Fail "ffmpeg not runnable: $ffmpegExe"
    }
    Push-Location $ScriptDir
    try {
        & $pythonExe -m pipeline.webui --check 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Info "pipeline.webui --check: OK"
        } else {
            & $pythonExe -c "import pipeline.webui; print('pipeline.webui import OK')"
            if ($LASTEXITCODE -ne 0) {
                Write-Fail "pipeline.webui could not be imported with $pythonExe. Check that the program files are complete."
            }
        }
    } finally { Pop-Location }
}

# ---------------------------------------------------------------- summary
Write-Step "Summary"
if ($script:Warnings.Count -gt 0) {
    Write-Host "Warnings:"
    foreach ($w in $script:Warnings) { Write-Host "  - $w" -ForegroundColor Yellow }
}
if ($script:Failures.Count -gt 0) {
    Write-Host "Failures:"
    foreach ($f in $script:Failures) { Write-Host "  - $f" -ForegroundColor Red }
    Write-Host ""
    Write-Host "Install finished WITH ERRORS. Fix the items above and re-run install.bat (downloads resume)."
    exit 1
}
Write-Host "Install OK."
Write-Host ""
Write-Host "Next steps:"
Write-Host "  1. Open config.json and fill in llm.api_key (DeepSeek or Volcengine Ark)."
Write-Host "  2. Double-click start.bat - it starts ComfyUI (8188), InfiniteTalk (8189)"
Write-Host "     and the web UI, then opens http://127.0.0.1:8765"
Write-Host "  3. Type a story outline (logline) in the web UI and review the storyboard."
exit 0

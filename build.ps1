<#
  ビルドスクリプト: exe + インストーラー + SHA256SUMS.txt を dist\ に作成
  必要: Python 3.12, Inno Setup 6 (winget install JRSoftware.InnoSetup)
#>
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$version = (Select-String -Path app.py -Encoding utf8 -Pattern '^__version__\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
Write-Host "== ScreenRecorder v$version =="

if (-not (Test-Path .venv)) { python -m venv .venv }
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -q --disable-pip-version-check --require-hashes -r requirements.lock
if ($LASTEXITCODE -ne 0) { throw "pip failed" }
& $py -m unittest discover tests
if ($LASTEXITCODE -ne 0) { throw "tests failed" }

Remove-Item build, dist -Recurse -Force -ErrorAction SilentlyContinue
& $py -m PyInstaller --noconfirm --clean --windowed --onedir --log-level WARN `
  --name ScreenRecorder --icon assets\app.ico --add-data "assets\app.ico;assets" `
  --collect-all windows_capture --collect-all pyaudiowpatch --collect-all imageio_ffmpeg `
  --collect-all faster_whisper --collect-all ctranslate2 --collect-all onnxruntime `
  app.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

# 発行元の署名(CI で署名の道具がそろっているときだけ。手元のビルドでは何もしない)
& .\.github\scripts\sign-files.ps1 "dist\ScreenRecorder\ScreenRecorder.exe"
if ($LASTEXITCODE -ne 0) { throw "signing ScreenRecorder.exe failed" }

$iscc = @(
  (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
  (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
  (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup 6 が見つかりません。 winget install JRSoftware.InnoSetup を実行してください" }
# 署名の道具があれば、インストーラーとアンインストーラーにも署名させる
$signArgs = @()
if ($env:ISCC_SIGN) { $signArgs = @($env:ISCC_SIGN, "/DSignToolName=artifactsign") }
& $iscc @signArgs "/DAppVersion=$version" "/Qp" installer\setup.iss
if ($LASTEXITCODE -ne 0) { throw "ISCC failed" }

$name = "ScreenRecorder-Setup-$version.exe"
& .\.github\scripts\sign-files.ps1 -VerifyOnly "dist\$name"
if ($LASTEXITCODE -ne 0) { throw "the installer is not signed correctly" }
# ハッシュ値は必ず署名のあとに作る
$hash = (Get-FileHash "dist\$name" -Algorithm SHA256).Hash.ToLower()
"$hash  $name" | Set-Content -Encoding ascii dist\SHA256SUMS.txt
Write-Host "installer: dist\$name"

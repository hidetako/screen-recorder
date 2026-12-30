# インストール → 起動 → 上書き更新 → アンインストールが正常にできるかを確かめる(CI 用)
$ErrorActionPreference = 'Stop'
$setup = (Get-Item dist\ScreenRecorder-Setup-*.exe).FullName
$dir = Join-Path $env:RUNNER_TEMP 'ScreenRecorder'
$exe = Join-Path $dir 'ScreenRecorder.exe'
$quiet = '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'

function Invoke-Checked($file, $arguments, $label) {
  $p = Start-Process $file -ArgumentList $arguments -PassThru
  if (-not $p.WaitForExit(150000)) { $p.Kill(); throw "$label が終わりませんでした" }
  if ($p.ExitCode -ne 0) { throw "$label に失敗しました ($($p.ExitCode))" }
  Write-Host "$label ok"
}

Invoke-Checked $setup ($quiet + "/DIR=`"$dir`"") 'インストール'
Invoke-Checked $exe '--version' '起動'
$stale = Join-Path $dir '_internal\stale.txt'
Set-Content $stale 'old'
Invoke-Checked $setup ($quiet + "/DIR=`"$dir`"") '上書き更新'
if (Test-Path $stale) { throw '更新後に古い部品が残っています' }
Invoke-Checked $exe '--version' '更新後の起動'
# アプリの「更新する」と同じ手順での入れ替え
$env:PYTHONUTF8 = '1'
& .\.venv\Scripts\python.exe tests\update_check.py $setup $exe
if ($LASTEXITCODE -ne 0) { throw '更新の確認に失敗しました' }
$uninstaller = Join-Path $dir 'unins000.exe'
& ./.github/scripts/sign-files.ps1 -VerifyOnly $exe $uninstaller
Invoke-Checked $uninstaller $quiet 'アンインストール'
for ($i = 0; $i -lt 30 -and (Test-Path $exe); $i++) { Start-Sleep 1 }
if (Test-Path $exe) { throw 'アンインストール後も本体が残っています' }
Write-Host '完了'

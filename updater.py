"""新しい版の確認と入れ替え。

GitHub の Releases だけと通信する。入れ替えるのは次をすべて満たすときだけ:
  1. SHA256SUMS.txt のハッシュ値と一致する
  2. Windows が有効と認める電子署名と、時刻の証明が付いている
  3. 発行元が、いま動いているアプリと同じ（違うときは利用者に確かめる）
発行元の名前は変わる予定があるため、書き込まずに証明書の識別番号で比べる。
"""
import hashlib
import json
import logging
import os
import re
import ssl
import subprocess
import urllib.request
from pathlib import Path

import truststore

log = logging.getLogger("updater")
REPO_URL = "https://github.com/hidetako/screen-recorder"
LATEST = REPO_URL + "/releases/latest"
MAX_BYTES = 600_000_000
NO_WINDOW = 0x08000000
POWERSHELL = str(Path(os.environ.get("SystemRoot", r"C:\Windows"))
                 / "System32/WindowsPowerShell/v1.0/powershell.exe")


class UpdateError(Exception):
    pass


def parse_version(text):
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, m.groups())) if m else None


def is_newer(candidate, current):
    a, b = parse_version(candidate), parse_version(current)
    return bool(a and b and a > b)


def setup_name(version):
    return f"ScreenRecorder-Setup-{version}.exe"


def release_page(version):
    return f"{REPO_URL}/releases/tag/v{version}"


def _open(url, timeout=20):
    # 証明書は Windows のものを使う（院内などで通信を検査する環境でもつながるように）
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    request = urllib.request.Request(url, headers={"User-Agent": "ScreenRecorder-Updater"})
    return urllib.request.urlopen(request, timeout=timeout, context=context)


def find_update(current):
    """新しい版があれば版の番号、なければ None。

    回数制限のある API は使わず、releases/latest の転送先から版を読む。
    """
    with _open(LATEST) as r:
        tag = r.geturl().rstrip("/").rsplit("/", 1)[-1]
    if not parse_version(tag):
        raise UpdateError(f"最新版を読み取れません: {tag[:40]}")
    version = tag.lstrip("v")
    return version if is_newer(version, current) else None


def expected_hash(sums, name):
    for line in sums.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    raise UpdateError("ハッシュ値の一覧に、対象のファイルがありません。")


def download(version, folder, progress=lambda ratio: None):
    """インストーラーを取得し、ハッシュ値を確かめてパスを返す"""
    if not parse_version(version):
        raise UpdateError("版の番号が正しくありません。")
    name = setup_name(version)
    base = f"{REPO_URL}/releases/download/v{version}/"
    with _open(base + "SHA256SUMS.txt") as r:
        want = expected_hash(r.read(100_000).decode("utf-8", "replace"), name)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("ScreenRecorder-Setup-*"):
        old.unlink(missing_ok=True)
    part, final = folder / (name + ".part"), folder / name
    digest, done = hashlib.sha256(), 0
    with _open(base + name, timeout=60) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        while chunk := r.read(1 << 18):
            done += len(chunk)
            if done > MAX_BYTES:
                raise UpdateError("ファイルが大きすぎます。")
            f.write(chunk)
            digest.update(chunk)
            progress(done / total if total else 0)
    if digest.hexdigest() != want:
        part.unlink(missing_ok=True)
        raise UpdateError("ダウンロードしたファイルが壊れています。")
    part.replace(final)
    return final


def _powershell_env(**extra):
    env = dict(os.environ, **extra)
    env.pop("PSModulePath", None)   # PowerShell 7 から起動されたときの読み込み失敗を防ぐ
    return env


def signature(path):
    """{'status', 'name', 'stamped', 'identity'}。identity は証明書が更新されても変わらない発行元の番号"""
    script = r"""
$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8
$s=Get-AuthenticodeSignature -LiteralPath $env:SR_TARGET; $c=$s.SignerCertificate; $ids=@(); $name=''
if($c){ $name=$c.GetNameInfo('SimpleName',$false)
 foreach($e in $c.Extensions){ if($e -is [Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]){
  foreach($o in $e.EnhancedKeyUsages){ if($o.Value -match '^1\.3\.6\.1\.4\.1\.311\.97\.\d+\.\d+\.\d+'){ $ids+=$o.Value } } } } }
@{status="$($s.Status)";name=$name;stamped=[bool]$s.TimeStamperCertificate;identity=($ids -join ',')} | ConvertTo-Json -Compress
"""
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
        env=_powershell_env(SR_TARGET=str(path)), stdin=subprocess.DEVNULL,
        capture_output=True, timeout=90, creationflags=NO_WINDOW)
    try:
        return json.loads(result.stdout.decode("utf-8-sig"))
    except ValueError:
        log.error("signature: %s", result.stderr.decode("utf-8", "replace")[-300:])
        raise UpdateError("電子署名を確認できませんでした。") from None


def verify(setup, running_exe):
    """署名を確かめる。発行元が同じなら None、違うなら新しい発行元の名前を返す。"""
    new = signature(setup)
    if new["status"] != "Valid" or not new["stamped"]:
        raise UpdateError(f"電子署名が正しくないため、更新を中止しました（{new['status']}）。")
    mine = signature(running_exe)
    same = mine["status"] == "Valid" and new["identity"] and new["identity"] == mine["identity"]
    return None if same else new["name"]


def install_after_exit(setup, exe, pid):
    """アプリの終了を待ってインストーラーを動かし、終わったらアプリを開き直す"""
    script = r"""
Wait-Process -Id ([int]$env:SR_PID) -Timeout 60 -ErrorAction SilentlyContinue
$p=Start-Process -FilePath $env:SR_SETUP -ArgumentList '/SILENT','/SUPPRESSMSGBOXES','/NORESTART' -PassThru -Wait
Start-Process -FilePath $env:SR_EXE
if($p.ExitCode -eq 0){ Remove-Item -LiteralPath $env:SR_SETUP -Force -ErrorAction SilentlyContinue }
"""
    env = _powershell_env(SR_PID=str(pid), SR_SETUP=str(setup), SR_EXE=str(exe))
    for key in list(env):   # 終了するアプリの一時的な設定を、開き直すアプリへ引き継がない
        if key.startswith("_PYI") or key in ("TCL_LIBRARY", "TK_LIBRARY"):
            del env[key]
    subprocess.Popen(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script],
        env=env, cwd=str(Path(setup).parent), stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)

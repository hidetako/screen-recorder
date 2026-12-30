"""更新の実地確認（GitHub の検査用 PC で使う）。
組み立てたインストーラーで入れたアプリを、同じインストーラーで更新し、開き直されることを見る。
使い方: python tests/update_check.py インストーラー 導入先の ScreenRecorder.exe
"""
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import updater


def running():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq ScreenRecorder.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, errors="replace").stdout
    return {int(line.split('","')[1]) for line in out.splitlines() if line.startswith('"Screen')}


setup, exe = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
copy = exe.parent.parent / "更新 テスト" / setup.name     # 空白と日本語を含む場所
copy.parent.mkdir(exist_ok=True)
copy.write_bytes(setup.read_bytes())
stale = exe.parent / "_internal" / "stale.txt"
stale.write_text("old")
app = subprocess.Popen([str(exe)])
time.sleep(8)
assert app.poll() is None, "アプリが起動しない"
updater.install_after_exit(copy, exe, app.pid)
time.sleep(3)
assert stale.exists(), "終了前に更新が始まった"
app.kill()
app.wait()
for _ in range(120):
    time.sleep(1)
    if not stale.exists() and running() - {app.pid}:
        break
new = running() - {app.pid}
assert not stale.exists(), "更新されていない"
assert new, "開き直されていない"
time.sleep(5)
assert running() & new, "開き直したアプリがすぐ終了した"
assert not copy.exists(), "使い終わったインストーラーが残っている"
for pid in running():
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
print("更新と再起動 ok")

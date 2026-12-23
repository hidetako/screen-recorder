"""書き起こし。音声認識はすべてこの PC 内で行う（音声を外部に送らない）。

初回だけ認識モデルを Hugging Face からダウンロードする。
進捗は JSON ファイルに書き、画面側がそれを読む。
"""
import json
import os
import subprocess
import time
from pathlib import Path

MODELS = {
    "高精度（初回 約1.6GB）": "large-v3-turbo",
    "軽量・高速（初回 約0.5GB）": "small",
}


def _stamp(sec, sep=","):
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02}{sep}{ms:03}"


def write_outputs(base, segments):
    """segments: [(開始秒, 終了秒, 文)] → .txt（時刻付き）と .srt（字幕）"""
    base = Path(base)
    txt, srt = base.with_suffix(".txt"), base.with_suffix(".srt")
    lines = [f"[{_stamp(s)[:8]}] {t}" for s, _e, t in segments]
    txt.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    blocks = [f"{i}\n{_stamp(s)} --> {_stamp(e)}\n{t}\n"
              for i, (s, e, t) in enumerate(segments, 1)]
    srt.write_text("\n".join(blocks), encoding="utf-8-sig")
    return txt, srt


def load_audio(media):
    """ffmpeg で 16kHz モノラルに変換して読み込む"""
    import imageio_ffmpeg
    import numpy as np
    result = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", str(media), "-vn",
         "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
        stdin=subprocess.DEVNULL, capture_output=True, creationflags=0x08000000)
    if result.returncode != 0 or not result.stdout:
        raise RuntimeError("ファイルから音声を読み込めませんでした。")
    return np.frombuffer(result.stdout, np.int16).astype(np.float32) / 32768


def run(media, model_name, model_dir, status_path):
    status_path = Path(status_path)

    def report(**kw):
        tmp = status_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(kw, ensure_ascii=False), encoding="utf-8")
        for _ in range(20):
            try:
                os.replace(tmp, status_path)
                return
            except PermissionError:  # 画面側が読み取り中
                time.sleep(0.05)

    try:
        report(state="loading")
        os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
        audio = load_audio(media)
        from faster_whisper import WhisperModel
        opts = dict(device="cpu", compute_type="int8", download_root=str(model_dir),
                    cpu_threads=max(4, (os.cpu_count() or 8) // 2))
        try:
            model = WhisperModel(model_name, local_files_only=True, **opts)
        except Exception:
            report(state="downloading")
            model = WhisperModel(model_name, **opts)
        report(state="running", progress=0.0)
        found, info = model.transcribe(
            audio, language="ja", vad_filter=True, beam_size=5,
            condition_on_previous_text=False)
        segments = []
        for seg in found:
            text = seg.text.strip()
            if text:
                segments.append((seg.start, seg.end, text))
            report(state="running", progress=min(1.0, seg.end / max(info.duration, 0.1)))
        if not segments:
            report(state="error", message="音声から話し声を検出できませんでした。")
            return 1
        txt, _srt = write_outputs(media, segments)
        report(state="done", txt=str(txt))
        return 0
    except Exception as e:
        report(state="error", message=f"{type(e).__name__}: {e}")
        return 1

"""録画エンジン。

映像: Windows Graphics Capture で取得 → 一定間隔で ffmpeg に渡して H.264 化
音声: WASAPI ループバック（PC の再生音）→ 無音区間を時計に合わせて補いながら保存
停止時に両者を MP4 にまとめる。途中で落ちても作業フォルダから復旧できる。
"""
import json
import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path

import cv2
import imageio_ffmpeg
import numpy as np
import pyaudiowpatch as pyaudio
from windows_capture import WindowsCapture

log = logging.getLogger("recorder")
NO_WINDOW = 0x08000000
MAX_SIZE = (3840, 2160)     # これより大きい画面は縮めて録る（H.264 変換の上限対策）
STALL_SECONDS = 5
PREROLL = 8                 # 変換の準備が済んだことを確かめるために先に流すコマ数
WORK_PREFIX = ".recording_"
_encoder = None


class RecorderError(Exception):
    pass


def output_size(width, height):
    """録画の大きさ。上限に収め、H.264 の都合で偶数にする。"""
    scale = min(1.0, MAX_SIZE[0] / width, MAX_SIZE[1] / height)
    return int(width * scale) & ~1, int(height * scale) & ~1


def ffmpeg():
    return imageio_ffmpeg.get_ffmpeg_exe()


def pick_encoder():
    """Intel のハードウェア変換が実際に動けば使い、だめなら CPU 変換にする。"""
    global _encoder
    if _encoder is None:
        qsv = ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", "22"]
        test = [ffmpeg(), "-v", "error", "-f", "lavfi", "-i",
                "color=size=640x360:rate=30:duration=0.3", "-pix_fmt", "nv12",
                *qsv, "-f", "null", "-"]
        try:
            ok = subprocess.run(test, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=20, creationflags=NO_WINDOW).returncode == 0
        except subprocess.TimeoutExpired:
            ok = False
        _encoder = (qsv, "nv12") if ok else (
            ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"], "yuv420p")
    return _encoder


class AudioTrack:
    """PC の再生音を保存する。

    ループバックは何も鳴っていない間データが来ないため、経過時間から
    不足分を求めて無音を書き足し、映像とのずれを防ぐ。
    """

    def __init__(self, path):
        self.pa = pyaudio.PyAudio()
        try:
            dev = self.pa.get_default_wasapi_loopback()
        except (OSError, LookupError) as e:
            self.pa.terminate()
            raise RecorderError("PCの再生音を取得できる出力機器が見つかりません。") from e
        self.device = dev["name"]
        self.rate = int(dev["defaultSampleRate"])
        self.channels = int(dev["maxInputChannels"])
        self._index = dev["index"]
        self.frame_bytes = self.channels * 2
        self.file = open(path, "wb", buffering=1 << 20)
        self.lock = threading.Lock()
        self.stream = None
        self.t0 = None
        self.written = 0
        self.level = 0.0
        self.last_sound = None
        self.error = None
        self._last_cb = None
        self._gaps = []
        self._check_at = 0.0
        self._skip = 0

    def start(self, t0):
        self.t0 = t0
        self.last_sound = t0
        self.stream = self.pa.open(
            format=pyaudio.paInt16, channels=self.channels, rate=self.rate,
            input=True, input_device_index=self._index,
            frames_per_buffer=self.rate // 50, stream_callback=self._callback)

    def _silence(self, frames):
        block = bytes(self.rate * self.frame_bytes)
        while frames > 0:
            n = min(frames, self.rate)
            self.file.write(block[:n * self.frame_bytes])
            self.written += n
            frames -= n

    def _callback(self, data, count, _info, _status):
        try:
            with self.lock:
                self._store(data, count, time.perf_counter())
        except Exception as e:  # コールバック内の例外は画面側で通知する
            self.error = str(e)
            return None, pyaudio.paAbort
        return None, pyaudio.paContinue

    def _store(self, data, count, now):
        if self.file.closed:
            return
        if self._skip:      # 進みすぎた分を捨てる
            cut = min(self._skip, count)
            self._skip -= cut
            data, count = data[cut * self.frame_bytes:], count - cut
            self._gaps, self._check_at = [], now + 5    # 捨て終わる前の値で二重に直さない
        gap = int((now - self.t0) * self.rate) - count - self.written
        if self._last_cb is None or now - self._last_cb > 0.5:
            self._silence(max(gap, 0))       # 無音明け（または固まったあと。1秒後に確かめる）
            self._gaps, self._check_at = [], now + 1
        else:
            # 遅延は gap を大きくするだけなので、最小値が本当のずれになる
            self._gaps.append(gap)
            if now >= self._check_at:
                drift = min(self._gaps)
                if drift > self.rate * 0.08:
                    self._silence(drift)
                elif drift < -self.rate * 0.08:
                    self._skip = -drift
                self._gaps, self._check_at = [], now + 5
        self._last_cb = now
        self.file.write(data)
        self.written += count
        if count:
            peak = int(np.abs(np.frombuffer(data, np.int16).astype(np.int32)).max())
            self.level = peak / 32768
            if peak > 60:
                self.last_sound = now

    def alive(self):
        try:
            return self.stream is not None and self.stream.is_active()
        except OSError:
            return False

    def current_level(self):
        if self._last_cb is None or time.perf_counter() - self._last_cb > 0.3:
            return 0.0
        return self.level

    def stop(self, duration):
        if self.stream is not None:
            try:
                self.stream.stop_stream()
                self.stream.close()
            except OSError:
                pass
        with self.lock:
            self._silence(int(duration * self.rate) - self.written)
            self.file.close()
        self.pa.terminate()


def fit(frame, width, height):
    """録画中に対象の大きさが変わっても、開始時の枠に縦横比を保って収める。"""
    h, w = frame.shape[:2]
    if (w, h) == (width, height):
        return frame
    if 0 <= w - width <= 1 and 0 <= h - height <= 1:
        # 切り出しただけでは連続したメモリにならず、ffmpeg へ渡せない
        return np.ascontiguousarray(frame[:height, :width])
    scale = min(width / w, height / h)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    canvas = np.zeros((height, width, 4), np.uint8)
    x, y = (width - nw) // 2, (height - nh) // 2
    canvas[y:y + nh, x:x + nw] = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
    return canvas


class Recorder:
    def __init__(self, out_path, fps=30, hwnd=None, monitor=None, crop=None, cursor=False):
        """hwnd か monitor（1始まり）を指定。crop は画面またはウィンドウの中の (左, 上, 右, 下)。

        crop は録画中に書き換えてよい（動画の位置が変わったときに追いかけるため）。
        """
        self.out_path = Path(out_path)
        self.fps = fps
        self.hwnd, self.monitor, self.crop, self.cursor = hwnd, monitor, crop, cursor
        self.work = self.out_path.parent / (WORK_PREFIX + self.out_path.stem)
        self.latest = None
        self.first = threading.Event()
        self.ready = threading.Event()
        self.stopping = threading.Event()
        self.closed = False
        self.error = None
        self.audio = None
        self.audio_error = None
        self.frames = 0
        self.lag = 0.0
        self.t0 = None
        self.proc = self.control = self.writer = self.log = None

    def start(self):
        self.work.mkdir(parents=True)
        try:
            self._start()
        except Exception:
            self._abort()
            raise

    def _start(self):
        target = {"window_hwnd": self.hwnd} if self.hwnd else {"monitor_index": self.monitor}
        try:
            cap = WindowsCapture(cursor_capture=self.cursor, draw_border=False, **target)
        except Exception:  # 枠線の非表示に対応しない Windows
            cap = WindowsCapture(cursor_capture=self.cursor, **target)

        @cap.event
        def on_frame_arrived(frame, _control):
            img = frame.frame_buffer
            crop = self.crop
            if crop:
                img = img[crop[1]:crop[3], crop[0]:crop[2]]
            if img.size:
                self.latest = img.copy()
                self.first.set()

        @cap.event
        def on_closed():
            self.closed = True

        self.control = cap.start_free_threaded()
        if not self.first.wait(5):
            raise RecorderError("画面を取得できませんでした。対象が最小化されていないか確認してください。")

        h, w = self.latest.shape[:2]
        self.width, self.height = w & ~1, h & ~1        # ffmpeg に渡す大きさ
        out_w, out_h = output_size(self.width, self.height)
        if self.width < 64 or self.height < 64:
            raise RecorderError("録画範囲が小さすぎます。")

        try:
            self.audio = AudioTrack(self.work / "audio.pcm")
        except RecorderError as e:
            self.audio_error = str(e)

        codec, pix = pick_encoder()
        meta = {"out": str(self.out_path), "fps": self.fps,
                "rate": self.audio.rate if self.audio else 0,
                "channels": self.audio.channels if self.audio else 0}
        (self.work / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        self.log = open(self.work / "ffmpeg.log", "wb")
        self.proc = subprocess.Popen(
            [ffmpeg(), "-y", "-v", "error", "-f", "rawvideo", "-probesize", "32",
             "-pix_fmt", "bgra",
             "-s", f"{self.width}x{self.height}", "-r", str(self.fps), "-i", "-",
             "-vf", f"scale={out_w}:{out_h}:out_color_matrix=bt709:out_range=tv,format={pix}",
             "-color_range", "tv", "-colorspace", "bt709",
             "-color_primaries", "bt709", "-color_trc", "bt709",
             *codec, "-g", str(self.fps * 2),
             # 途中で落ちても直前まで残るよう、1秒ごとに書き出す
             "-cluster_time_limit", "1000", "-flush_packets", "1",
             str(self.work / "video.mkv")],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self.log,
            creationflags=NO_WINDOW)

        self.writer = threading.Thread(target=self._write_loop, daemon=True)
        self.writer.start()
        if not self.ready.wait(20):
            raise RecorderError(self.error or "映像の変換を始められませんでした。")
        if self.audio:
            self.audio.start(self.t0)

    def _write_loop(self):
        try:
            # ハードウェア変換は準備に1〜2秒かかり、その間は書き込みが止まる。
            # 先に数コマ流して準備を待ち、そこを録画の始まりとする（冒頭が静止画になるのを防ぐ）
            for _ in range(PREROLL):
                self.proc.stdin.write(fit(self.latest, self.width, self.height).data)
                self.frames += 1
            now = time.perf_counter()
            self.t0 = now - self.frames / self.fps
            self._progress = (self.frames, now)
            self.ready.set()
            while not self.stopping.is_set():
                due = self.t0 + self.frames / self.fps
                now = time.perf_counter()
                self.lag = max(0.0, now - due)
                if now < due:
                    self.stopping.wait(due - now)
                    continue
                self.proc.stdin.write(fit(self.latest, self.width, self.height).data)
                self.frames += 1
        except Exception as e:  # ここで黙って止まると、録画中の表示のまま何も残らない
            if not self.stopping.is_set():
                log.exception("video writer")
                self.error = f"映像の書き込みに失敗しました（{type(e).__name__}: {e}）。"

    def check(self):
        """録画が進んでいるかを確かめ、止まっていれば理由を返す。画面側が定期的に呼ぶ。"""
        if self.error:
            return self.error
        now = time.perf_counter()
        frames, since = self._progress
        if self.frames != frames:
            self._progress = (self.frames, now)
        elif now - since > STALL_SECONDS:
            self.error = "映像の書き込みが止まりました。"
        if self.proc.poll() is not None:
            self.error = "映像の変換が途中で終了しました。"
        if self.error:
            log.error("%s frames=%s ffmpeg=%s", self.error, self.frames, self.proc.poll())
        return self.error

    def low_disk(self):
        """MP4 にまとめる分の空きがなくなりそうなら True"""
        try:
            used = (self.work / "video.mkv").stat().st_size
        except OSError:
            used = 0
        need = used * 1.05 + self.elapsed() * 24000 + 300e6
        return shutil.disk_usage(self.work).free < need

    def elapsed(self):
        return time.perf_counter() - self.t0 if self.t0 else 0.0

    def _stop_capture(self):
        if self.control:
            try:
                self.control.stop()
            except Exception:
                pass  # 対象ウィンドウが閉じて既に終了している場合
            self.control = None

    def stop(self):
        """録画を終えて MP4 を作り、そのパスを返す。"""
        self.stopping.set()
        if self.audio:
            try:
                self.audio.stop(self.frames / self.fps)
            except Exception:
                log.exception("audio stop")
        self.writer.join(10)
        if self.writer.is_alive():      # 書き込みが詰まったまま戻らない
            self.proc.kill()
            self.writer.join(5)
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            code = self.proc.wait(60)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            code = self.proc.wait()
        self.log.close()
        self._stop_capture()
        log.info("stop frames=%s size=%sx%s ffmpeg=%s", self.frames, self.width, self.height, code)
        return finalize(self.work)

    def _abort(self):
        self.stopping.set()
        self._stop_capture()
        if self.proc:
            self.proc.kill()
            self.proc.wait()
        if self.log:
            self.log.close()
        if self.audio:
            try:
                self.audio.stop(0)
            except Exception:
                pass
        shutil.rmtree(self.work, ignore_errors=True)


def unique_path(path):
    path = Path(path)
    n, candidate = 2, path
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        n += 1
    return candidate


def _run(cmd):
    result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                            creationflags=NO_WINDOW)
    return result.returncode == 0, result.stderr.decode("utf-8", "replace").strip()[-400:]


def finalize(work):
    """作業フォルダの映像と音声を MP4 にまとめる。成功したときだけ作業フォルダを消す。

    映像が読めないときは、音声だけでも .m4a で残す。
    """
    work = Path(work)
    meta = json.loads((work / "meta.json").read_text(encoding="utf-8"))
    out = unique_path(work.parent / Path(meta["out"]).name)
    part = work / "result.mp4"
    video = work / "video.mkv"
    cmd = [ffmpeg(), "-y", "-v", "error", "-i", str(video)]
    pcm = work / "audio.pcm"
    has_audio = bool(meta["rate"]) and pcm.exists() and pcm.stat().st_size > 0
    if has_audio:
        sound = ["-f", "s16le", "-ar", str(meta["rate"]), "-ac", str(meta["channels"]),
                 "-i", str(pcm)]
        aac = ["-c:a", "aac", "-b:a", "192k", "-ac", "2"]
        cmd += [*sound, "-map", "0:v", "-map", "1:a", *aac]
    cmd += ["-c:v", "copy", "-movflags", "+faststart", str(part)]
    ok, detail = _run(cmd)
    if not ok or not part.exists():
        log.error("finalize %s: %s", work, detail)
        readable, _ = _run([ffmpeg(), "-v", "error", "-i", str(video), "-map", "0:v",
                            "-frames:v", "1", "-f", "null", "-"])
        if has_audio and not readable:
            part = work / "result.m4a"
            ok, _ = _run([ffmpeg(), "-y", "-v", "error", *sound, *aac, str(part)])
            if ok:
                out = unique_path(out.with_suffix(".m4a"))
                part.replace(out)
                shutil.rmtree(work, ignore_errors=True)
                return out
        raise RecorderError(f"MP4の作成に失敗しました。録画データは {work} に残しています。")
    part.replace(out)
    shutil.rmtree(work, ignore_errors=True)
    return out


def leftovers(folder):
    """前回異常終了した録画の作業フォルダ"""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    return [p for p in folder.glob(WORK_PREFIX + "*")
            if (p / "meta.json").exists() and (p / "video.mkv").exists()]

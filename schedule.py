"""開始と終了の予約の計算（画面から切り離してテストできるようにしてある）"""
import re
import unicodedata
from datetime import datetime, timedelta

NOW, AFTER, AT = "すぐ", "分後", "時刻"
MANUAL, FOR, UNTIL = "手動で停止", "分間", "時刻"
START_MODES = [NOW, AFTER, AT]
STOP_MODES = [MANUAL, FOR, UNTIL]
MAX_MINUTES = 24 * 60


class ScheduleError(Exception):
    pass


def _normal(text):
    return unicodedata.normalize("NFKC", str(text)).strip()


def parse_minutes(text, label):
    s = _normal(text)
    if not s.isascii() or not s.isdigit() or not 1 <= int(s) <= MAX_MINUTES:
        raise ScheduleError(f"{label}は 1〜{MAX_MINUTES} 分の数字で入れてください。")
    return timedelta(minutes=int(s))


def parse_clock(text, label):
    """19:30、9:05、1930、19時30分、19時 を受け付ける（24時間表記）"""
    s = _normal(text)
    m = (re.fullmatch(r"(\d{1,2}):(\d{2})", s) or re.fullmatch(r"(\d{2})(\d{2})", s)
         or re.fullmatch(r"(\d{1,2})時(?:(\d{1,2})分)?", s))
    if m:
        hour, minute = int(m[1]), int(m[2] or 0)
        if hour < 24 and minute < 60:
            return hour, minute
    raise ScheduleError(f"{label}は 19:30 のように24時間表記で入れてください。")


def next_clock(clock, after):
    """after より後で、最初にその時刻になる日時"""
    t = after.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
    return t if t > after else t + timedelta(days=1)


def start_at(mode, value, now):
    """開始する日時。「すぐ」なら None"""
    if mode == AFTER:
        return now + parse_minutes(value, "開始までの時間")
    if mode == AT:
        return next_clock(parse_clock(value, "開始時刻"), now)
    return None


def stop_at(mode, value, start):
    """終了する日時。手動なら None"""
    if mode == FOR:
        return start + parse_minutes(value, "録画する時間")
    if mode == UNTIL:
        return next_clock(parse_clock(value, "終了時刻"), start)
    return None


def say_clock(t, now):
    days = (t.date() - now.date()).days
    day = {0: "", 1: "明日 "}.get(days, f"{t.month}/{t.day} ")
    return f"{day}{t:%H:%M}"


def say_length(delta):
    minutes = round(delta.total_seconds() / 60)
    h, m = divmod(minutes, 60)
    return (f"{h}時間" if h else "") + (f"{m}分" if m or not h else "")


def describe(start, stop, now):
    begin = start or now
    parts = []
    if start:
        parts.append(f"{say_clock(start, now)} に開始（{say_length(start - now)}後）")
    if stop:
        parts.append(f"{say_clock(stop, now)} に終了（録画 {say_length(stop - begin)}）")
    return " → ".join(parts)


def doubts(start, stop, now):
    """打ち間違いらしい予約なら、確かめる文を返す"""
    if start and start - now > timedelta(hours=12):
        return f"開始は {say_clock(start, now)}（{say_length(start - now)}後）です。"
    if stop and stop - (start or now) > timedelta(hours=12):
        return f"録画する時間が {say_length(stop - (start or now))} になります。"
    return None

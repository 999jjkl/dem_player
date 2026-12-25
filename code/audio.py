# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 999jjkl
"""audio.py — playback backends (miniaudio / FFmpeg / libopenmpt / FluidSynth)."""
from __future__ import annotations

import array
import os
import queue
import re
import struct
import subprocess
import sys
import tempfile
import time
import threading
import wave
import ctypes
from abc import ABC, abstractmethod

from core import app_dir, log, resource_path, resource_candidates, subprocess_hidden_kwargs, same_path

SAMPLE_RATE = 44100
CHANNELS = 2
# WASAPI has asked for 38400 frames in one callback. The decoder
# buffer is max(frames_to_read, 16384), so allocate well above that
# and never send() more than one slice of it.
_STREAM_ALLOC_FRAMES = 262144
_STREAM_PULL_FRAMES = 4096
OUT_RATES = (8000, 11025, 16000, 22050, 32000, 44100, 48000, 88200, 96000, 176400, 192000)
OUT_BITS = (8, 16, 32)
# User picks a layout. The number is the channel ceiling. 11.1.4+ does not downmix.
NO_DEVICE = "__none__"
OUT_LAYOUTS = (
    ("1.0", 1),
    ("2.0", 2),
    ("2.1", 3),
    ("3.0", 3),
    ("3.1", 4),
    ("4.0", 4),
    ("4.1", 5),
    ("5.1", 6),
    ("5.2", 7),
    ("7.2", 9),
    ("7.1", 8),
    ("5.1.2", 8),
    ("5.1.4", 10),
    ("7.1.2", 10),
    ("7.1.4", 12),
    ("9.1.6", 16),
    ("11.1.4+", 32),
)
OUT_LAYOUT_MAP = dict(OUT_LAYOUTS)

try:
    import miniaudio
    HAS_MINIAUDIO = True
except ImportError:
    miniaudio = None
    HAS_MINIAUDIO = False


# ---------- native search path (Windows DLL resolve) ----------
_DLL_PATHS_READY = False


def _prepare_native_search_path() -> str:
    """Put the app folder on the Windows DLL search path (libopenmpt / fluidsynth)."""
    global _DLL_PATHS_READY
    base = app_dir()
    if _DLL_PATHS_READY:
        return base
    extra = [base]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        extra.append(meipass)
    if sys.platform == "win32":
        add = getattr(os, "add_dll_directory", None)
        for d in extra:
            if add:
                try:
                    add(d)
                except Exception:
                    pass
            try:
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            except Exception:
                pass
    _DLL_PATHS_READY = True
    return base


def _first_existing(names) -> str | None:
    for name in names:
        for p in resource_candidates(name):
            if os.path.isfile(p):
                return p
        if os.path.isfile(name):
            return os.path.abspath(name)
    return None


def _ffmpeg_bin() -> str:
    p = _first_existing(("ffmpeg.exe", "ffmpeg"))
    return p or "ffmpeg"


def _fluidsynth_bin() -> str | None:
    return _first_existing(("fluidsynth.exe", "fluidsynth"))


def _openmpt123_bin() -> str | None:
    return _first_existing(("openmpt123.exe", "openmpt123"))


def _soundfont_path() -> str | None:
    return _first_existing((
        "soundfont.sf2",
        "FluidR3_GM.sf2",
        "weedsgm3.sf2",
        "GeneralUser GS.sf2",
        "GeneralUserGS.sf2",
        os.path.join("SoundFonts", "soundfont.sf2"),
        os.path.join("SoundFonts", "GeneralUser GS.sf2"),
    ))


def _openmpt_lib():
    _prepare_native_search_path()
    names = [
        resource_path("libopenmpt.dll"),
        resource_path("openmpt.dll"),
        resource_path("libopenmpt.so.0"),
        resource_path("libopenmpt.so"),
        resource_path("libopenmpt.dylib"),
        "libopenmpt.dll",
        "openmpt.dll",
        "libopenmpt.so.0",
        "libopenmpt.so",
        "libopenmpt.dylib",
    ]
    for n in names:
        try:
            if os.path.sep in n or n.lower().endswith(".dll"):
                if os.path.isabs(n) or os.path.sep in n:
                    if not os.path.isfile(n):
                        continue
            return ctypes.CDLL(n)
        except OSError:
            continue
    return None


def _preload_fluidsynth_dll() -> str | None:
    _prepare_native_search_path()
    names = (
        "libfluidsynth-3.dll",
        "libfluidsynth.dll",
        "fluidsynth.dll",
        "libfluidsynth-3.so",
        "libfluidsynth.so.3",
        "libfluidsynth.so",
        "libfluidsynth.dylib",
    )
    for n in names:
        p = resource_path(n)
        if not os.path.isfile(p):
            continue
        try:
            ctypes.CDLL(p)
            return p
        except OSError as e:
            log(f"[fluidsynth] preload {p} failed: {e}", 30)
    return None


def probe_ffmpeg() -> str:
    p = _ffmpeg_bin()
    if os.path.isfile(p):
        return p
    return "ffmpeg (PATH)" if shutil_which(p) else ""


def shutil_which(cmd: str) -> str | None:
    from shutil import which
    return which(cmd)


def probe_openmpt() -> str:
    """Prefer the exe path. Do not CDLL-load libopenmpt just to say it exists."""
    p = _openmpt123_bin()
    if p:
        return p
    for n in ("libopenmpt.dll", "openmpt.dll"):
        cand = resource_path(n)
        if os.path.isfile(cand):
            return cand
    return ""


def probe_fluidsynth() -> str:
    """File check only. Do not import pyfluidsynth here (that slows startup)."""
    p = _fluidsynth_bin()
    if p:
        return p
    for n in ("libfluidsynth-3.dll", "libfluidsynth.dll", "fluidsynth.dll"):
        cand = resource_path(n)
        if os.path.isfile(cand):
            return cand
    return ""


def probe_soundfont() -> str:
    return _soundfont_path() or ""


_DEVICE_CACHE = None
_DEVICE_CACHE_AT = 0.0
_GENERIC_DEV = re.compile(r"^(device|output)\s*\d+$", re.IGNORECASE)


def _wasapi_output_names():
    """Real endpoint names (Speakers, Headphones...). sounddevice is imported only here."""
    try:
        import sounddevice as sd
        apis = list(sd.query_hostapis())
        names = []
        for d in sd.query_devices():
            if int(d.get("max_output_channels") or 0) < 1:
                continue
            host = str(apis[int(d["hostapi"])]["name"])
            if "WASAPI" in host.upper():
                names.append(str(d["name"]))
        return names
    except Exception as e:
        log(f"[Audio] output names: {e}", 30)
        return []


def list_output_devices():
    """Return [(id, label), ...]. id is the miniaudio index so device0 still maps."""
    global _DEVICE_CACHE, _DEVICE_CACHE_AT
    now = time.monotonic()
    if _DEVICE_CACHE is not None and (now - _DEVICE_CACHE_AT) < 8:
        return list(_DEVICE_CACHE)
    results = []
    if not HAS_MINIAUDIO:
        return results
    try:
        devices = miniaudio.Devices()
        playbacks = list(devices.get_playbacks())
    except Exception as e:
        log(f"[Audio] device list failed: {e}", 30)
        return results
    friendly = None
    for i, d in enumerate(playbacks):
        raw = _dev_field(d, "name", "") or ""
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        raw = str(raw).strip()
        label = raw
        if (not label) or _GENERIC_DEV.match(label):
            if friendly is None:
                friendly = _wasapi_output_names()
            if i < len(friendly):
                label = friendly[i]
            else:
                label = f"Output {i}"
        results.append((str(i), label))
    _DEVICE_CACHE = results
    _DEVICE_CACHE_AT = now
    return list(results)


def _is_stream_url(path: str) -> bool:
    p = str(path or "").strip().lower()
    return p.startswith(("http://", "https://", "mms://", "mmsh://", "rtmp://", "rtmps://", "rtsp://"))


def _dev_field(d, key, default=""):
    """miniaudio 1.6+ get_playbacks() returns dicts. Older builds used objects."""
    if isinstance(d, dict):
        return d.get(key, default)
    return getattr(d, key, default)


def _find_device_id(name: str):
    if not name or not HAS_MINIAUDIO:
        return None
    try:
        devices = list(miniaudio.Devices().get_playbacks())
    except Exception:
        return None
    stored = str(name).strip()
    if stored.isdigit():
        i = int(stored)
        if 0 <= i < len(devices):
            return _dev_field(devices[i], "id", None)
        return None
    for d in devices:
        raw = _dev_field(d, "name", "") or ""
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        if str(raw) == stored:
            return _dev_field(d, "id", None)
    for did, label in list_output_devices():
        if stored == label and str(did).isdigit():
            i = int(did)
            if 0 <= i < len(devices):
                return _dev_field(devices[i], "id", None)
    return None


def _write_wav_s16(path: str, pcm: bytes, sample_rate: int = SAMPLE_RATE, channels: int = CHANNELS) -> bool:
    try:
        with wave.open(path, "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(2)
            w.setframerate(sample_rate)
            w.writeframes(pcm)
        return os.path.isfile(path) and os.path.getsize(path) > 128
    except Exception as e:
        log(f"[wav] write failed: {e}", 40)
        return False


def _cleanup_file(path: str | None) -> None:
    if not path:
        return
    try:
        if os.path.isfile(path):
            os.remove(path)
    except Exception:
        pass


_FFMPEG_LAST_ERROR = ""


def ffmpeg_last_error() -> str:
    return _FFMPEG_LAST_ERROR


def _ffmpeg_decode_to_wav(filepath: str, cancel=None) -> str | None:
    """Decode a local file to a temp WAV. cancel() True kills ffmpeg (UI stays free)."""
    global _FFMPEG_LAST_ERROR
    _FFMPEG_LAST_ERROR = ""
    exe = _ffmpeg_bin()
    if not exe or (not os.path.isfile(exe) and not shutil_which(exe)):
        _FFMPEG_LAST_ERROR = "Need ffmpeg.exe next to the player for this format"
        log(f"[ffmpeg] {_FFMPEG_LAST_ERROR}", 40)
        return None
    fd, tmp = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    cmd = [
        exe, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-i", filepath,
        "-f", "wav", "-acodec", "pcm_s16le",
        "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), tmp,
    ]
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            **subprocess_hidden_kwargs(),
        )
    except Exception as e:
        _FFMPEG_LAST_ERROR = f"ffmpeg failed to start: {e}"
        log(f"[ffmpeg] {_FFMPEG_LAST_ERROR}", 40)
        _cleanup_file(tmp)
        return None

    # Always drain stderr. Reading it only after the process exits deadlocks as
    # soon as ffmpeg fills the pipe buffer (~64 KB) and blocks in write().
    err_tail = {"data": b""}

    def _drain(pipe):
        buf = b""
        try:
            while True:
                chunk = pipe.read(1024)
                if not chunk:
                    break
                buf = (buf + chunk)[-400:]
        except Exception:
            pass
        err_tail["data"] = buf

    drain_thread = threading.Thread(
        target=_drain, args=(proc.stderr,), daemon=True)
    drain_thread.start()

    try:
        while proc.poll() is None:
            if cancel is not None and cancel():
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
                _FFMPEG_LAST_ERROR = "cancelled"
                log(f"[ffmpeg] decode cancelled {filepath}", 30)
                _cleanup_file(tmp)
                return None
            time.sleep(0.05)
        drain_thread.join(0.5)
        err = err_tail["data"] or b""
        if proc.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) < 128:
            detail = err.decode("utf-8", "ignore").strip().splitlines()
            tail = detail[-1] if detail else ""
            _FFMPEG_LAST_ERROR = "Cannot decode (file damaged or unsupported)"
            if tail:
                _FFMPEG_LAST_ERROR += f": {tail[:160]}"
            log(f"[ffmpeg] decode failed rc={proc.returncode} {tail}", 40)
            _cleanup_file(tmp)
            return None
        return tmp
    except Exception as e:
        _FFMPEG_LAST_ERROR = f"ffmpeg decode error: {e}"
        log(f"[ffmpeg] {_FFMPEG_LAST_ERROR}", 40)
        try:
            proc.kill()
        except Exception:
            pass
        _cleanup_file(tmp)
        return None


# ---------- MIDI / RMI ----------
def extract_smf_bytes(filepath: str) -> bytes | None:
    """Return Standard MIDI File bytes. Handles .mid and RIFF-wrapped .rmi."""
    try:
        with open(filepath, "rb") as f:
            data = f.read()
    except Exception as e:
        log(f"[midi] read failed: {e}", 40)
        return None
    if not data:
        return None
    if data.startswith(b"MThd"):
        return data
    idx = data.find(b"MThd")
    if idx >= 0:
        return data[idx:]
    log("[midi] no MThd chunk (not a MIDI/RMI SMF)", 40)
    return None


def _read_vlq(data: bytes, i: int):
    value = 0
    n = len(data)
    while i < n:
        b = data[i]
        i += 1
        value = (value << 7) | (b & 0x7F)
        if not (b & 0x80):
            break
    return value, i


def parse_smf(data: bytes):
    """Return (ticks_per_beat, events) where events are (tick, status, a, b, extra).

    extra is used for tempo (us per quarter) when status == 0xFF and a == 0x51.
    """
    if not data or not data.startswith(b"MThd"):
        return 480, [], False
    if len(data) < 14:
        return 480, [], False
    hdr_len = struct.unpack(">I", data[4:8])[0]
    _fmt, ntrks, division = struct.unpack(">HHH", data[8:14])
    if division & 0x8000:
        # SMPTE — treat fps*tpf as ticks/sec, fake 1_000_000 us "beat" of 1 second
        fps = 128 - ((division >> 8) & 0x7F)
        tpf = division & 0xFF
        tpq = max(1, fps * tpf)
        smpte = True
    else:
        tpq = max(1, division)
        smpte = False
    i = 8 + hdr_len
    events = []
    n = len(data)
    tracks_parsed = 0
    while i + 8 <= n and tracks_parsed < ntrks:
        if data[i:i + 4] != b"MTrk":
            i += 1
            continue
        tlen = struct.unpack(">I", data[i + 4:i + 8])[0]
        i += 8
        end = min(n, i + tlen)
        tick = 0
        running = 0
        while i < end:
            delta, i = _read_vlq(data, i)
            tick += delta
            if i >= end:
                break
            b = data[i]
            if b >= 0x80:
                status = b
                i += 1
                if b < 0xF0:
                    running = status
            else:
                status = running
                if status < 0x80:
                    i += 1
                    continue
            stype = status & 0xF0
            if status == 0xFF:
                if i >= end:
                    break
                meta = data[i]
                i += 1
                mlen, i = _read_vlq(data, i)
                payload = data[i:i + mlen]
                i += mlen
                if meta == 0x2F:
                    break
                if meta == 0x51 and len(payload) >= 3:
                    us = (payload[0] << 16) | (payload[1] << 8) | payload[2]
                    events.append((tick, 0xFF, 0x51, us, None))
            elif status in (0xF0, 0xF7):
                slen, i = _read_vlq(data, i)
                i += slen
            elif stype in (0xC0, 0xD0):
                a = data[i] if i < end else 0
                i += 1
                events.append((tick, status, a, 0, None))
            else:
                a = data[i] if i < end else 0
                b2 = data[i + 1] if i + 1 < end else 0
                i += 2
                events.append((tick, status, a, b2, None))
        tracks_parsed += 1
        i = end
    events.sort(key=lambda e: e[0])
    return tpq, events, smpte


def _samples_to_s16le(raw) -> bytes:
    """Convert pyfluidsynth get_samples() output to interleaved s16le bytes."""
    if raw is None:
        return b""
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    if isinstance(raw, array.array):
        if raw.typecode == "h":
            return raw.tobytes()
        samples = array.array("h")
        for v in raw:
            iv = int(v)
            if iv > 32767:
                iv = 32767
            elif iv < -32768:
                iv = -32768
            samples.append(iv)
        return samples.tobytes()
    try:
        import numpy as np
        arr = np.asarray(raw)
        if arr.dtype.kind == "f":
            arr = (arr.astype(np.float32).reshape(-1) * 32767.0).clip(-32768, 32767)
            return arr.astype("<i2").tobytes()
        if arr.dtype.kind in "iu":
            return arr.astype("<i2", copy=False).reshape(-1).tobytes()
    except Exception:
        pass
    samples = array.array("h")
    for v in raw:
        try:
            fv = float(v)
        except Exception:
            continue
        if -1.5 <= fv <= 1.5:
            iv = int(fv * 32767)
        else:
            iv = int(fv)
        if iv > 32767:
            iv = 32767
        elif iv < -32768:
            iv = -32768
        samples.append(iv)
    return samples.tobytes()


def render_midi_pyfluidsynth(smf_bytes: bytes, sf2: str) -> bytes | None:
    """Render SMF to interleaved s16le stereo PCM via pyfluidsynth (no audio driver)."""
    _preload_fluidsynth_dll()
    try:
        import fluidsynth
    except Exception as e:
        log(f"[fluidsynth] pyfluidsynth import: {e}", 30)
        return None
    parsed = parse_smf(smf_bytes)
    if len(parsed) == 3:
        tpq, events, smpte = parsed
    else:
        tpq, events = parsed
        smpte = False
    if not events:
        log("[fluidsynth] MIDI has no events", 40)
        return None

    try:
        fs = fluidsynth.Synth(samplerate=float(SAMPLE_RATE), gain=1.2)
    except Exception as e:
        log(f"[fluidsynth] Synth(): {e}", 40)
        return None
    try:
        sfid = fs.sfload(sf2)
        if sfid is None or sfid < 0:
            log("[fluidsynth] sfload failed", 40)
            return None
        for ch in range(16):
            try:
                fs.program_select(ch, sfid, 0, 0)
            except Exception:
                try:
                    fs.sfont_select(ch, sfid)
                    fs.program_change(ch, 0)
                except Exception:
                    pass

        us_per_qn = 500000
        chunks = []
        last_tick = 0
        sr = SAMPLE_RATE

        def ticks_to_frames(dticks: int, tempo: int) -> int:
            if dticks <= 0:
                return 0
            if smpte:
                return int(dticks * sr / max(1, tpq))
            return int(dticks * (tempo / 1_000_000.0) * sr / tpq)

        def pull(nframes: int):
            if nframes <= 0:
                return
            remain = nframes
            while remain > 0:
                n = min(remain, 2048)
                raw = fs.get_samples(n)
                if raw is None:
                    break
                chunks.append(_samples_to_s16le(raw))
                remain -= n

        for tick, status, a, b, _extra in events:
            dt = tick - last_tick
            if dt > 0:
                pull(ticks_to_frames(dt, us_per_qn))
                last_tick = tick
            stype = status & 0xF0
            chan = status & 0x0F
            try:
                if status == 0xFF and a == 0x51:
                    us_per_qn = max(1, int(b))
                elif stype == 0x90:
                    if b <= 0:
                        fs.noteoff(chan, a)
                    else:
                        fs.noteon(chan, a, b)
                elif stype == 0x80:
                    fs.noteoff(chan, a)
                elif stype == 0xB0:
                    fs.cc(chan, a, b)
                elif stype == 0xC0:
                    fs.program_change(chan, a)
                elif stype == 0xD0:
                    if hasattr(fs, "channel_pressure"):
                        fs.channel_pressure(chan, a)
                elif stype == 0xE0:
                    val = (b << 7) | a
                    fs.pitch_bend(chan, val)
                elif stype == 0xA0:
                    if hasattr(fs, "key_pressure"):
                        fs.key_pressure(chan, a, b)
            except Exception:
                pass

        pull(int(sr * 1.5))  # release tail
        pcm = b"".join(chunks)
        if len(pcm) < 256:
            log("[fluidsynth] render produced no audio", 40)
            return None
        return pcm
    except Exception as e:
        log(f"[fluidsynth] render: {e}", 40)
        return None
    finally:
        try:
            fs.delete()
        except Exception:
            pass


# ---------- abstract ----------
class AudioBackend(ABC):
    @abstractmethod
    def play(self, filepath: str, start_ms: int = 0) -> bool: ...
    @abstractmethod
    def stop(self) -> None: ...
    @abstractmethod
    def pause(self) -> None: ...
    @abstractmethod
    def resume(self) -> None: ...
    @abstractmethod
    def is_playing(self) -> bool: ...
    @abstractmethod
    def set_volume(self, vol_percent: int) -> None: ...
    @abstractmethod
    def get_time(self): ...
    @abstractmethod
    def get_position(self) -> float: ...
    @abstractmethod
    def set_position(self, ratio: float) -> None: ...
    @abstractmethod
    def get_level(self): ...
    @abstractmethod
    def free(self) -> None: ...


# ---------- miniaudio PCM pump ----------
_NP = None


def _numpy():
    """Lazy numpy. Used so the audio callback does not loop samples in Python."""
    global _NP
    if _NP is False:
        return None
    if _NP is None:
        try:
            import numpy as np
            _NP = np
        except Exception:
            _NP = False
            return None
    return _NP


def _file_bits(fmt) -> int:
    name = str(fmt or "").upper()
    if "UNSIGNED8" in name or name in ("8", "U8"):
        return 8
    if "32" in name or "FLOAT" in name:
        return 32
    return 16


def layout_channel_count(layout) -> int:
    try:
        return int(OUT_LAYOUT_MAP.get(str(layout), 2))
    except (TypeError, ValueError):
        return 2


def _clamp_output(file_rate, file_bits, file_ch, want_rate, want_bits, want_ch):
    """User picks the ceiling. If the file is lower, keep the file's own value."""
    rate = int(want_rate or SAMPLE_RATE)
    if rate not in OUT_RATES:
        rate = 44100
    bits = int(want_bits or 16)
    if bits not in OUT_BITS:
        bits = 16
    ch = int(want_ch or 2)
    if ch < 1:
        ch = 1
    if ch > 32:
        ch = 32
    fr = int(file_rate or 0)
    fb = int(file_bits or 0)
    fc = int(file_ch or 0)
    if 0 < fr < rate:
        rate = fr
    if 0 < fb < bits:
        bits = 8 if fb <= 8 else 16
    if 0 < fc < ch:
        ch = fc
    return rate, bits, ch


def _sample_layout(bits):
    if bits <= 8:
        fmt = miniaudio.SampleFormat.UNSIGNED8 if HAS_MINIAUDIO else None
        return fmt, "B", 128, 128
    if bits >= 32:
        fmt = miniaudio.SampleFormat.SIGNED32 if HAS_MINIAUDIO else None
        return fmt, "i", 2147483647, 0
    fmt = miniaudio.SampleFormat.SIGNED16 if HAS_MINIAUDIO else None
    return fmt, "h", 32767, 0


def _layout_from_type(typecode):
    if not HAS_MINIAUDIO:
        return None
    if typecode == "B":
        return miniaudio.SampleFormat.UNSIGNED8
    if typecode == "i":
        return miniaudio.SampleFormat.SIGNED32
    return miniaudio.SampleFormat.SIGNED16


class MiniaudioBackend(AudioBackend):
    """Direct decode+play for WAV/MP3/FLAC/OGG (and anything miniaudio can open)."""

    def __init__(self, device_name: str = "", on_end=None):
        self.device_name = device_name
        self.on_end = on_end
        self._device = None
        self._device_rate = 0
        self._lock = threading.Lock()
        self._paused = False
        self._stopped = True
        self._ended = False
        self._volume = 0.5
        self._frames_played = 0
        self._total_frames = 0
        self._sample_rate = SAMPLE_RATE
        self._channels = CHANNELS
        self._samp_type = "h"
        self._samp_peak = 32767
        self._silence = 0
        self._filepath = ""
        self._start_ms = 0
        self._last_amp = 0.0
        self._pcm_chunk = None
        self._end_sent = False
        self._stream_error = False
        self._device_sig = None
        self._extras = []
        self._extra_qs = []
        self.out_rate = SAMPLE_RATE
        self.out_bits = 16
        self.out_channels = CHANNELS
        self.extra_devices = []
        self.last_error = ""

    def set_output_format(self, rate, bits, channels):
        try:
            rate = int(rate)
        except (TypeError, ValueError):
            rate = SAMPLE_RATE
        if rate not in OUT_RATES:
            rate = SAMPLE_RATE
        try:
            bits = int(bits)
        except (TypeError, ValueError):
            bits = 16
        if bits not in OUT_BITS:
            bits = 16
        self.out_rate = rate
        self.out_bits = bits
        try:
            ch = int(channels or 2)
        except (TypeError, ValueError):
            ch = 2
        self.out_channels = 1 if ch < 1 else 32 if ch > 32 else ch

    def set_extra_devices(self, names):
        self.extra_devices = [str(n or "") for n in (names or [])][:2]

    def play(self, filepath, start_ms=0):
        if not HAS_MINIAUDIO:
            self.last_error = "miniaudio not installed (pip install miniaudio)"
            log("[miniaudio] not installed", 40)
            return False
        self._stop_device(close=False)
        if not os.path.isfile(filepath):
            self.last_error = f"missing file: {filepath}"
            log(f"[miniaudio] missing {filepath}", 30)
            return False
        try:
            info = miniaudio.get_file_info(filepath)
        except Exception as e:
            self.last_error = f"cannot open: {e}"
            log(f"[miniaudio] cannot open {filepath}: {e}", 30)
            return False

        self._filepath = filepath
        self._start_ms = start_ms or 0
        self._stream_error = False
        file_rate = int(getattr(info, "sample_rate", 0) or 0) or SAMPLE_RATE
        file_ch = int(getattr(info, "nchannels", 0) or 0) or CHANNELS
        file_bits = _file_bits(getattr(info, "sample_format", None))
        use_rate, use_bits, use_ch = _clamp_output(
            file_rate, file_bits, file_ch,
            self.out_rate, self.out_bits, self.out_channels,
        )
        sample_format, typecode, peak, silence = _sample_layout(use_bits)
        self._sample_rate = use_rate
        self._channels = use_ch
        self._samp_type = typecode
        self._samp_peak = peak
        self._silence = silence
        file_frames = int(getattr(info, "nframes", 0) or getattr(info, "num_frames", 0) or 0)
        if file_frames <= 0 and getattr(info, "duration", 0):
            file_frames = int(float(info.duration) * file_rate)
        if file_rate > 0 and use_rate != file_rate:
            self._total_frames = int(file_frames * use_rate / file_rate)
        else:
            self._total_frames = file_frames
        seek_frame = int(use_rate * self._start_ms / 1000.0) if self._start_ms else 0
        self._frames_played = seek_frame
        self._stopped = False
        self._paused = False
        self._ended = False
        self._end_sent = False
        log(
            f"[miniaudio] format file={file_rate}Hz/{file_bits}bit/{file_ch}ch "
            f"use={use_rate}Hz/{use_bits}bit/{use_ch}ch",
            20,
        )

        try:
            stream = miniaudio.stream_file(
                filepath,
                output_format=sample_format,
                nchannels=use_ch,
                sample_rate=use_rate,
                frames_to_read=_STREAM_ALLOC_FRAMES,
                seek_frame=seek_frame,
            )
            # stream_file() already primes the generator. A second next()
            # reads frames_to_read samples and throws them away.
        except StopIteration:
            self.last_error = "empty stream"
            log("[miniaudio] empty stream", 30)
            return False
        except Exception as e:
            self.last_error = f"stream failed: {e}"
            log(f"[miniaudio] stream_file failed: {e}", 30)
            return False

        wrapped = self._wrap_stream(stream)
        try:
            next(wrapped)
        except StopIteration:
            self.last_error = "empty stream"
            return False

        if not self._start_device(wrapped):
            return False
        self._clock_origin_ms = int(self._start_ms or 0)
        self._clock_accum = 0.0
        # Device buffer is ahead of the speaker. Keep the clock on the sound, not the read.
        self._clock_mark = time.monotonic() + (50 / 1000.0)
        self._clock_running = True
        self.last_error = ""
        log(f"[miniaudio] playing {filepath} start_ms={start_ms}", 20)
        return True

    def _start_device(self, wrapped) -> bool:
        """Reuse the open device when the format matches. Creating one is the ~500ms hit."""
        rate = int(self._sample_rate or SAMPLE_RATE)
        sig = (rate, int(self._channels or CHANNELS), self._samp_type)
        if self._device is not None and self._device_sig != sig:
            self._stop_device(close=True)
            self._stopped = False
        self._close_extras()

        def _open(device_name):
            kwargs = dict(
                output_format=_layout_from_type(self._samp_type),
                nchannels=sig[1],
                sample_rate=rate,
                buffersize_msec=20,
                callback_periods=2,
            )
            if device_name == NO_DEVICE:
                if HAS_MINIAUDIO and hasattr(miniaudio, "Backend"):
                    kwargs["backends"] = [miniaudio.Backend.NULL]
                log("[miniaudio] no device, clock only", 20)
            else:
                try:
                    kwargs["device_id"] = _find_device_id(device_name)
                except Exception as e:
                    log(f"[miniaudio] device id lookup failed: {e}", 30)
                    kwargs["device_id"] = None
            try:
                dev = miniaudio.PlaybackDevice(**kwargs)
            except Exception:
                if "device_id" in kwargs and kwargs["device_id"] is not None:
                    kwargs["device_id"] = None
                    dev = miniaudio.PlaybackDevice(**kwargs)
                else:
                    raise
            self._arm_playback(dev, wrapped)
            return dev

        try:
            if self._device is None:
                self._device = _open(self.device_name)
                self._device_rate = rate
                self._device_sig = sig
            else:
                self._arm_playback(self._device, wrapped)
            self._open_extras(sig)
            return True
        except Exception as e:
            log(f"[miniaudio] reuse failed ({e}), reopening", 30)
            self._stop_device(close=True)
            self._stopped = False
            try:
                self._device = _open(self.device_name)
                self._device_rate = rate
                self._device_sig = sig
                self._open_extras(sig)
                return True
            except Exception as e2:
                self.last_error = f"device: {e2}"
                log(f"[miniaudio] PlaybackDevice failed: {e2}", 40)
                self._device = None
                self._device_rate = 0
                self._device_sig = None
                return False

    def _silence_gen(self):
        typecode = self._samp_type or "h"
        fill = int(self._silence or 0)
        ch = max(1, int(self._channels or 1))

        def gen():
            nframes = yield b""
            while True:
                nframes = yield self._silence_block(nframes, typecode, fill, ch)

        g = gen()
        next(g)
        return g

    def _silence_block(self, nframes, typecode=None, fill=None, ch=None):
        typecode = typecode or self._samp_type or "h"
        fill = int(self._silence if fill is None else fill)
        ch = max(1, int(self._channels if ch is None else ch))
        n = max(1, int(nframes or 1))
        return array.array(typecode, [fill] * (n * ch))

    def _clip_frames(self, samples, nframes):
        """Device rejects a callback that returns more frames than it asked for."""
        ch = max(1, int(self._channels or 1))
        n = int(nframes or 0)
        if n <= 0 or samples is None:
            return samples
        need = n * ch
        if len(samples) > need:
            return samples[:need]
        return samples

    def _arm_playback(self, dev, wrapped):
        """ma_device_start fills one buffer before you hear anything, and WASAPI
        drops it. That buffer was the first 500–1000ms of the song. Fill it
        with silence, then switch to the file so sample 0 is what gets played."""
        try:
            if getattr(dev, "callback_generator", None) is not None or getattr(dev, "running", False):
                dev.callback_generator = None
                dev.stop()
        except Exception:
            pass
        dev.start(self._silence_gen())
        dev.callback_generator = wrapped

    def _open_extras(self, sig):
        primary = str(self.device_name or "")
        seen = {primary}
        for name in list(self.extra_devices or [])[:2]:
            if name == NO_DEVICE:
                continue
            key = str(name or "")
            if key in seen:
                log(f"[miniaudio] skip duplicate output '{key or 'default'}'", 20)
                continue
            seen.add(key)
            q = queue.Queue(maxsize=16)
            gen = self._extra_gen(q)
            try:
                next(gen)
                device_id = _find_device_id(key)
                dev = miniaudio.PlaybackDevice(
                    output_format=_layout_from_type(self._samp_type),
                    nchannels=sig[1],
                    sample_rate=sig[0],
                    device_id=device_id,
                    buffersize_msec=50,
                )
                dev.start(gen)
            except Exception as e:
                log(f"[miniaudio] extra output '{key}' failed: {e}", 40)
                continue
            self._extra_qs.append(q)
            self._extras.append(dev)
            log(f"[miniaudio] extra output '{key or 'default'}'", 20)

    def _extra_gen(self, q):
        def gen():
            num_frames = yield b""
            try:
                while True:
                    n = max(1, int(num_frames or 1))
                    try:
                        chunk = q.get(timeout=0.4)
                    except queue.Empty:
                        if self._stopped or self._ended:
                            return
                        num_frames = yield self._silence_block(n)
                        continue
                    if chunk is None or self._stopped:
                        return
                    num_frames = yield self._clip_frames(chunk, n)
            except GeneratorExit:
                return

        return gen()

    def _fanout(self, samples):
        for q in self._extra_qs:
            try:
                q.put_nowait(samples)
            except queue.Full:
                try:
                    q.get_nowait()
                except Exception:
                    pass
                try:
                    q.put_nowait(samples)
                except Exception:
                    pass

    def _close_extras(self):
        for q in self._extra_qs:
            try:
                q.put_nowait(None)
            except Exception:
                pass
        self._extra_qs = []
        for dev in self._extras:
            try:
                dev.stop()
            except Exception:
                pass
            try:
                dev.close()
            except Exception:
                pass
        self._extras = []

    def _shape_chunk(self, samples, vol):
        """Meter the dry signal, then apply volume. Level stays up when volume is 0."""
        typecode = self._samp_type or "h"
        if not isinstance(samples, array.array):
            samples = array.array(typecode, samples)
        n = len(samples)
        if n <= 0:
            self._last_amp = 0.0
            self._pcm_chunk = None
            return samples
        peak = float(self._samp_peak or 32767)
        silence = int(self._silence or 0)
        np = _numpy()
        if np is not None and typecode in ("h", "i", "B"):
            dtype = {"h": np.int16, "i": np.int32, "B": np.uint8}[typecode]
            dry = np.frombuffer(samples, dtype=dtype)
            take = dry[:2048]
            self._pcm_chunk = take.copy()
            if typecode == "B":
                centered = take.astype(np.float32) - 128.0
                self._last_amp = min(1.0, float(np.max(np.abs(centered))) / 128.0) if take.size else 0.0
            else:
                self._last_amp = min(1.0, float(np.max(np.abs(take))) / peak) if take.size else 0.0
            if vol >= 0.999:
                return samples
            if vol <= 0.001:
                if typecode == "B":
                    return array.array("B", [128] * n)
                return array.array(typecode, bytes(n * samples.itemsize))
            if typecode == "B":
                centered = (dry.astype(np.float32) - 128.0) * float(vol)
                scaled = np.clip(centered + 128.0, 0, 255).astype(np.uint8)
            else:
                lo, hi = (-peak, peak) if typecode != "B" else (0, 255)
                scaled = np.clip(dry.astype(np.float32) * float(vol), lo, hi).astype(dtype)
            return array.array(typecode, scaled.tobytes())
        step = max(1, n // 48)
        found = 0
        for i in range(0, n, step):
            a = int(samples[i]) - silence
            if a < 0:
                a = -a
            if a > found:
                found = a
        self._last_amp = min(1.0, found / peak) if peak else 0.0
        self._pcm_chunk = samples
        if vol >= 0.999:
            return samples
        if vol <= 0.001:
            if typecode == "B":
                return array.array("B", [128] * n)
            return array.array(typecode, bytes(n * samples.itemsize))
        amp = int(vol * 256)
        scaled = array.array(typecode, bytes(n * samples.itemsize))
        for i, s in enumerate(samples):
            if typecode == "B":
                v = 128 + (((int(s) - 128) * amp) >> 8)
                if v < 0:
                    v = 0
                elif v > 255:
                    v = 255
            else:
                v = (int(s) * amp) >> 8
                if v > peak:
                    v = int(peak)
                elif v < -peak:
                    v = int(-peak)
            scaled[i] = v
        return scaled

    def _pull_frames(self, stream, num_frames):
        """Never ask the decoder for more frames than its scratch buffer."""
        need = int(num_frames or 0)
        ch = max(1, int(self._channels or CHANNELS))
        if need <= 0:
            # stream_file() already primed the decoder. A bare next() here would
            # throw its first buffer away, which is the start of the song.
            need = 1
        parts = []
        guard = 0
        ask_cap = _STREAM_PULL_FRAMES
        while need > 0 and guard < 128:
            guard += 1
            ask = min(ask_cap, need)
            try:
                part = stream.send(ask)
            except Exception as e:
                msg = str(e)
                if "storage" in msg and ask > 256:
                    ask_cap = max(256, ask // 2)
                    log(f"[miniaudio] pull shrink to {ask_cap} ({msg})", 30)
                    continue
                raise
            if not part:
                break
            if not isinstance(part, array.array):
                part = array.array(self._samp_type or "h", part)
            got = len(part) // ch
            if got > ask:
                part = part[: ask * ch]
                got = ask
            if got <= 0:
                break
            parts.append(part)
            need -= got
            if got < ask:
                break
        if not parts:
            return None
        if len(parts) == 1:
            out = parts[0]
        else:
            out = array.array(parts[0].typecode)
            for part in parts:
                out.extend(part)
        cap = int(num_frames or 0) * ch
        if cap and len(out) > cap:
            out = out[:cap]
        return out

    def _wrap_stream(self, stream):
        ch = max(1, int(self._channels or CHANNELS))

        def gen():
            num_frames = yield b""
            buffer_miss = 0
            try:
                while True:
                    n = max(1, int(num_frames or 1))
                    with self._lock:
                        stopped = self._stopped
                        paused = self._paused
                        vol = self._volume
                    if stopped:
                        return
                    if paused:
                        num_frames = yield self._silence_block(n)
                        continue
                    try:
                        chunk = self._pull_frames(stream, n)
                    except StopIteration:
                        self._ended = True
                        self._fire_end()
                        return
                    except Exception as e:
                        msg = str(e)
                        if "storage" in msg:
                            buffer_miss += 1
                            log(f"[miniaudio] stream buffer {msg}", 30)
                            if buffer_miss > 4:
                                self.last_error = msg
                                self._stream_error = True
                                self._ended = True
                                self._fire_end()
                                return
                            num_frames = yield self._silence_block(n)
                            continue
                        log(f"[miniaudio] stream error: {e}", 40)
                        self.last_error = str(e)
                        self._stream_error = True
                        self._ended = True
                        self._fire_end()
                        return
                    if not chunk:
                        self._ended = True
                        self._fire_end()
                        return
                    samples = self._clip_frames(self._shape_chunk(chunk, vol), n)
                    self._fanout(samples)
                    buffer_miss = 0
                    num_frames = yield samples
            except GeneratorExit:
                return

        return gen()

    def _fire_end(self):
        if self._end_sent:
            return
        self._end_sent = True
        cb = self.on_end
        if cb:
            try:
                cb()
            except Exception as e:
                log(f"[miniaudio] on_end error: {e}", 30)

    def _stop_device(self, close=True):
        with self._lock:
            self._stopped = True
            self._paused = False
        dev = self._device
        # Drop the generator before ma_device_stop. Stop still runs one callback,
        # and a too-long buffer there is the "frames from callback exceeds maximum" dialog.
        self._silence_device(dev)
        for extra in list(self._extras):
            self._silence_device(extra)
        self._close_extras()
        if dev is not None:
            try:
                dev.stop()
            except Exception:
                pass
            if close:
                try:
                    dev.close()
                except Exception:
                    pass
                self._device = None
                self._device_rate = 0
        self._ended = False
        if close:
            self._last_amp = 0.0

    def _silence_device(self, dev):
        if dev is None:
            return
        try:
            dev.callback_generator = None
        except Exception:
            pass

    def stop(self):
        self._freeze_clock()
        # Keep the device open so the next play does not pay WASAPI startup.
        self._stop_device(close=False)

    def pause(self):
        self._freeze_clock()
        with self._lock:
            self._paused = True

    def resume(self):
        with self._lock:
            self._paused = False
        if not self._ended and not self._stopped:
            self._clock_mark = time.monotonic() + (50 / 1000.0)
            self._clock_running = True

    def _freeze_clock(self):
        if getattr(self, "_clock_running", False):
            self._clock_accum += max(0.0, time.monotonic() - self._clock_mark)
            self._clock_running = False

    def _clock_ms(self):
        origin = int(getattr(self, "_clock_origin_ms", 0) or 0)
        accum = float(getattr(self, "_clock_accum", 0.0) or 0.0)
        if getattr(self, "_clock_running", False):
            accum += time.monotonic() - self._clock_mark
        if accum < 0:
            accum = 0.0
        return origin + int(accum * 1000)

    def is_playing(self):
        return (self._device is not None) and (not self._stopped) and (not self._paused) and (not self._ended)

    def set_volume(self, vol_percent):
        with self._lock:
            self._volume = max(0.0, min(1.0, vol_percent / 100.0))

    def get_time(self):
        if self._sample_rate <= 0:
            return -1, -1
        total = int(self._total_frames * 1000 / self._sample_rate) if self._total_frames else -1
        curr = self._clock_ms()
        if total > 0 and curr > total:
            curr = total
        return curr, total

    def get_position(self):
        curr, total = self.get_time()
        if not total or total <= 0 or curr is None or curr < 0:
            return 0.0
        return max(0.0, min(1.0, curr / total))

    def set_position(self, ratio):
        if not self._filepath:
            return
        ratio = max(0.0, min(1.0, ratio))
        total_ms = 0
        if self._total_frames and self._sample_rate:
            total_ms = int(self._total_frames * 1000 / self._sample_rate)
        self.play(self._filepath, start_ms=int(total_ms * ratio))

    def get_level(self):
        a = self._last_amp
        return a, a

    def get_spectrum_bands(self):
        samples = self._pcm_chunk
        if samples is None:
            return (0.0, 0.0, 0.0)
        try:
            n = len(samples)
        except Exception:
            return (0.0, 0.0, 0.0)
        if n < 64:
            return (0.0, 0.0, 0.0)
        # The output format is whatever the user picked, so a hard-coded /32768
        # made the bars sit near zero at 8 bit and pin at 32 bit.
        typecode = getattr(self, "_samp_type", "h") or "h"
        if typecode == "B":
            scale, center = 128.0, 128.0
        elif typecode == "i":
            scale, center = 2147483648.0, 0.0
        else:
            scale, center = 32768.0, 0.0
        np = _numpy()
        if np is not None:
            arr = (np.asarray(samples, dtype=np.float32).reshape(-1) - center) / scale
            n = int(arr.size)
            third = max(1, n // 3)

            def rms(part):
                if part.size == 0:
                    return 0.0
                return float(min(1.0, (float(np.mean(part * part)) ** 0.5) * 2))

            return (rms(arr[:third]), rms(arr[third:third * 2]), rms(arr[third * 2:]))
        n = min(n, 2048)
        third = n // 3

        def rms_py(start, end):
            s = 0
            c = 0
            for i in range(start, end, 2):
                v = (samples[i] - center) / scale
                s += v * v
                c += 1
            if c == 0:
                return 0.0
            return min(1.0, (s / c) ** 0.5 * 2)

        return (rms_py(0, third), rms_py(third, third * 2), rms_py(third * 2, n))

    def free(self):
        self._stop_device(close=True)


class FFmpegBackend(MiniaudioBackend):
    """Local files: ffmpeg → WAV. Stream URLs: ffmpeg PCM pipe (live radio / HLS)."""

    def __init__(self, device_name="", on_end=None):
        super().__init__(device_name=device_name, on_end=on_end)
        self._tmp = None
        self._proc = None
        self._pcm_q = None

    def play(self, filepath, start_ms=0):
        if _is_stream_url(filepath):
            return self._play_url(filepath, start_ms=start_ms)
        self._kill_ffmpeg()
        if self._tmp and os.path.isfile(self._tmp) and same_path(filepath, self._tmp):
            return super().play(filepath, start_ms=start_ms)
        wav = self._decode_to_wav(filepath)
        if not wav:
            self.last_error = self.last_error or "ffmpeg decode failed"
            return False
        old = self._tmp
        self._tmp = None
        ok = super().play(wav, start_ms=start_ms)
        if ok:
            self._tmp = wav
        else:
            _cleanup_file(wav)
        if old and not same_path(old, wav):
            _cleanup_file(old)
        return ok

    def _kill_ffmpeg(self):
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=1)
        except Exception:
            pass

    def _ffmpeg_reader(self, proc, q):
        try:
            out = proc.stdout
            while out is not None:
                data = out.read(8192)
                if not data:
                    break
                while True:
                    try:
                        q.put(data, timeout=0.2)
                        break
                    except queue.Full:
                        if self._proc is not proc:
                            return
        except Exception as e:
            log(f"[ffmpeg] stream read: {e}", 30)
        try:
            q.put(None, timeout=0.5)
        except Exception:
            pass

    def _ffmpeg_err(self, proc):
        try:
            err = proc.stderr.read() if proc.stderr else b""
            if err:
                log("[ffmpeg] " + err[-400:].decode("utf-8", "ignore").strip(), 30)
        except Exception:
            pass

    def _play_url(self, url, start_ms=0):
        if not HAS_MINIAUDIO:
            self.last_error = "miniaudio not installed"
            return False
        exe = _ffmpeg_bin()
        if not exe:
            self.last_error = "need ffmpeg.exe next to the player to play stream URLs"
            return False
        self._kill_ffmpeg()
        self._stop_device(close=False)
        cmd = [exe, "-nostdin", "-hide_banner", "-loglevel", "error"]
        if start_ms and int(start_ms) > 0:
            cmd += ["-ss", f"{int(start_ms) / 1000.0:.3f}"]
        cmd += [
            "-i", url, "-vn",
            "-f", "s16le", "-acodec", "pcm_s16le",
            "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
            "pipe:1",
        ]
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                bufsize=0, **subprocess_hidden_kwargs(),
            )
        except Exception as e:
            self.last_error = f"ffmpeg: {e}"
            log(f"[ffmpeg] stream start failed: {e}", 40)
            return False
        q = queue.Queue(maxsize=32)
        self._proc = proc
        self._pcm_q = q
        threading.Thread(target=self._ffmpeg_reader, args=(proc, q), daemon=True).start()
        threading.Thread(target=self._ffmpeg_err, args=(proc,), daemon=True).start()

        self._filepath = url
        self._start_ms = start_ms or 0
        self._sample_rate = SAMPLE_RATE
        self._total_frames = 0
        self._frames_played = 0
        self._stopped = False
        self._paused = False
        self._ended = False
        self._end_sent = False
        self._last_amp = 0.0
        wrapped = self._url_generator()
        try:
            next(wrapped)
        except StopIteration:
            self._kill_ffmpeg()
            self.last_error = "empty stream"
            return False
        if not self._start_device(wrapped):
            self._kill_ffmpeg()
            return False
        self._clock_origin_ms = int(self._start_ms or 0)
        self._clock_accum = 0.0
        self._clock_mark = time.monotonic() + (50 / 1000.0)
        self._clock_running = True
        self.last_error = ""
        log(f"[ffmpeg] streaming {url}", 20)
        return True

    def _url_generator(self):
        pending = b""

        def gen():
            nonlocal pending
            num_frames = yield b""
            try:
                while True:
                    frames = max(1, int(num_frames or 1))
                    with self._lock:
                        if self._stopped:
                            return
                        paused = self._paused
                        vol = self._volume
                    if paused:
                        num_frames = yield self._silence_block(frames, "h", 0, CHANNELS)
                        continue
                    want = frames * CHANNELS * 2
                    q = self._pcm_q
                    while len(pending) < want:
                        if q is None:
                            self._ended = True
                            self._fire_end()
                            return
                        try:
                            chunk = q.get(timeout=0.3)
                        except queue.Empty:
                            proc = self._proc
                            if proc is not None and proc.poll() is not None and q.empty() and not pending:
                                self._ended = True
                                self._fire_end()
                                return
                            num_frames = yield self._silence_block(frames, "h", 0, CHANNELS)
                            break
                        if chunk is None:
                            if not pending:
                                self._ended = True
                                self._fire_end()
                                return
                            break
                        pending += chunk
                    else:
                        data = pending[:want]
                        pending = pending[want:]
                        if len(data) % 2:
                            pending = data[-1:] + pending
                            data = data[:-1]
                        if not data:
                            num_frames = yield self._silence_block(frames, "h", 0, CHANNELS)
                            continue
                        samples = self._clip_frames(self._shape_chunk(array.array("h", data), vol), frames)
                        if samples:
                            self._frames_played += len(samples) // CHANNELS
                        num_frames = yield samples
                        continue
            except GeneratorExit:
                return

        return gen()

    def stop(self):
        self._kill_ffmpeg()
        super().stop()
        if self._tmp and os.path.exists(self._tmp):
            try:
                os.remove(self._tmp)
            except Exception:
                pass
            self._tmp = None

    def free(self):
        self._kill_ffmpeg()
        super().free()

    def _decode_to_wav(self, filepath):
        wav = _ffmpeg_decode_to_wav(filepath)
        if not wav:
            self.last_error = ffmpeg_last_error() or "ffmpeg cannot decode this file (is ffmpeg.exe next to the player?)"
        return wav


class OpenMptBackend(MiniaudioBackend):
    """Render tracker modules with openmpt123.exe (then ctypes / ffmpeg), play WAV."""

    def __init__(self, device_name="", on_end=None):
        super().__init__(device_name=device_name, on_end=on_end)
        self._tmp = None

    def play(self, filepath, start_ms=0):
        if self._tmp and os.path.isfile(self._tmp) and same_path(filepath, self._tmp):
            return super().play(filepath, start_ms=start_ms)
        wav = self._render(filepath)
        if not wav:
            return False
        old = self._tmp
        self._tmp = None
        ok = super().play(wav, start_ms=start_ms)
        if ok:
            self._tmp = wav
        else:
            _cleanup_file(wav)
        if old and not same_path(old, wav):
            _cleanup_file(old)
        return ok

    def _render(self, filepath):
        _prepare_native_search_path()
        wav = self._render_openmpt123(filepath)
        if wav:
            return wav
        wav = self._render_ctypes(filepath)
        if wav:
            return wav
        wav = _ffmpeg_decode_to_wav(filepath)
        if wav:
            log("[openmpt] ffmpeg fallback ok", 20)
            return wav
        if not probe_openmpt():
            self.last_error = "need openmpt123.exe (or libopenmpt.dll) next to the player"
        else:
            self.last_error = "openmpt123 / libopenmpt could not render this module"
        return None

    def _bind(self, lib):
        try:
            lib.openmpt_module_destroy.argtypes = [ctypes.c_void_p]
            lib.openmpt_module_destroy.restype = None
        except Exception:
            pass
        try:
            lib.openmpt_module_read_interleaved_stereo.restype = ctypes.c_size_t
            lib.openmpt_module_read_interleaved_stereo.argtypes = [
                ctypes.c_void_p, ctypes.c_int32, ctypes.c_size_t, ctypes.POINTER(ctypes.c_short)
            ]
        except Exception:
            pass
        try:
            lib.openmpt_module_set_repeat_count.argtypes = [ctypes.c_void_p, ctypes.c_int32]
            lib.openmpt_module_set_repeat_count.restype = None
        except Exception:
            pass

    def _create_module(self, lib, data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))
        if hasattr(lib, "openmpt_module_create_from_memory2"):
            lib.openmpt_module_create_from_memory2.restype = ctypes.c_void_p
            lib.openmpt_module_create_from_memory2.argtypes = [
                ctypes.c_void_p, ctypes.c_size_t,
                ctypes.c_void_p, ctypes.c_void_p,
                ctypes.c_void_p, ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_int),
                ctypes.c_void_p,
            ]
            err = ctypes.c_int(0)
            mod = lib.openmpt_module_create_from_memory2(
                ctypes.cast(buf, ctypes.c_void_p), len(data),
                None, None, None, None, ctypes.byref(err), None,
            )
            if mod:
                return mod, buf
            log(f"[openmpt] create_from_memory2 err={err.value}", 30)
        if hasattr(lib, "openmpt_module_create_from_memory"):
            lib.openmpt_module_create_from_memory.restype = ctypes.c_void_p
            lib.openmpt_module_create_from_memory.argtypes = [
                ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
            ]
            mod = lib.openmpt_module_create_from_memory(
                ctypes.cast(buf, ctypes.c_void_p), len(data), None, None, None
            )
            if mod:
                return mod, buf
        return None, buf

    def _render_ctypes(self, filepath):
        lib = _openmpt_lib()
        if lib is None:
            return None
        try:
            with open(filepath, "rb") as f:
                data = f.read()
        except Exception as e:
            log(f"[openmpt] read failed: {e}", 40)
            return None
        if not data:
            return None
        self._bind(lib)
        mod, _keep = self._create_module(lib, data)
        if not mod:
            log("[openmpt] null module", 40)
            return None
        try:
            try:
                lib.openmpt_module_set_repeat_count(mod, 0)
            except Exception:
                pass
            frames = 2048
            pcm = (ctypes.c_short * (frames * CHANNELS))()
            chunks = []
            max_bytes = SAMPLE_RATE * CHANNELS * 2 * 60 * 30
            total = 0
            while total < max_bytes:
                n = lib.openmpt_module_read_interleaved_stereo(mod, SAMPLE_RATE, frames, pcm)
                if not n:
                    break
                nbytes = int(n) * CHANNELS * 2
                chunks.append(bytes(pcm)[:nbytes])
                total += nbytes
            if not chunks:
                log("[openmpt] zero frames", 40)
                return None
            fd, tmp = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            if _write_wav_s16(tmp, b"".join(chunks)):
                log("[openmpt] ctypes render ok", 20)
                return tmp
            try:
                os.remove(tmp)
            except Exception:
                pass
            return None
        except Exception as e:
            log(f"[openmpt] ctypes failed: {e}", 40)
            return None
        finally:
            try:
                lib.openmpt_module_destroy(mod)
            except Exception:
                pass

    def _render_openmpt123(self, filepath):
        exe = _openmpt123_bin()
        if not exe:
            log("[openmpt123] exe not found", 30)
            return None

        fd, tmp = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            os.remove(tmp)
        except Exception:
            pass

        cmds = [
            [exe, "--batch", "--quiet", "--force", "-o", tmp, filepath],
            [exe, "--render", "--quiet", "--force", "-o", tmp, filepath],
            [exe, "--render", "--force", "--output-type", "wav", "-o", tmp, filepath],
            [exe, "--output", tmp, filepath],
            [exe, "-o", tmp, filepath],
        ]
        for cmd in cmds:
            try:
                r = subprocess.run(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=180,
                    **subprocess_hidden_kwargs(),
                )
                if r.returncode == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 128:
                    log(f"[openmpt123] rendered {filepath}", 20)
                    return tmp
                err = (r.stderr or b"")[-200:].decode("utf-8", "ignore")
                log(f"[openmpt123] rc={r.returncode} {err}", 30)
            except subprocess.TimeoutExpired:
                log("[openmpt123] timeout", 40)
            except Exception as e:
                log(f"[openmpt123] {e}", 40)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
        return None

    def stop(self):
        super().stop()
        if self._tmp and os.path.exists(self._tmp):
            try:
                os.remove(self._tmp)
            except Exception:
                pass
            self._tmp = None


class FluidSynthBackend(MiniaudioBackend):
    """Render MIDI/RMI with FluidSynth CLI or pyfluidsynth → WAV → miniaudio."""

    def __init__(self, device_name="", on_end=None):
        super().__init__(device_name=device_name, on_end=on_end)
        self._tmp = None
        self._mid_tmp = None

    def play(self, filepath, start_ms=0):
        if self._tmp and os.path.isfile(self._tmp) and same_path(filepath, self._tmp):
            return super().play(filepath, start_ms=start_ms)
        wav = self._render_midi(filepath)
        if not wav:
            return False
        old = self._tmp
        self._tmp = None
        ok = super().play(wav, start_ms=start_ms)
        if ok:
            self._tmp = wav
        else:
            _cleanup_file(wav)
        if old and not same_path(old, wav):
            _cleanup_file(old)
        return ok

    def _smf_path(self, filepath) -> str | None:
        smf = extract_smf_bytes(filepath)
        if not smf:
            self.last_error = "not a valid MIDI / RMI file"
            return None
        if smf.startswith(b"MThd") and filepath.lower().endswith((".mid", ".midi", ".kar")):
            try:
                with open(filepath, "rb") as f:
                    if f.read(4) == b"MThd":
                        return filepath
            except Exception:
                pass
        fd, tmp = tempfile.mkstemp(suffix=".mid")
        os.close(fd)
        try:
            with open(tmp, "wb") as f:
                f.write(smf)
            old = self._mid_tmp
            self._mid_tmp = tmp
            if old and old != tmp:
                _cleanup_file(old)
            return tmp
        except Exception as e:
            log(f"[fluidsynth] write temp mid: {e}", 40)
            _cleanup_file(tmp)
            return None

    def _render_midi(self, filepath):
        sf2 = _soundfont_path()
        if not sf2:
            self.last_error = "need soundfont.sf2 next to the player (MIDI)"
            log("[fluidsynth] soundfont.sf2 missing", 40)
            return None

        mid = self._smf_path(filepath)
        if not mid:
            return None

        # 1) CLI — -a file so it does not try to open a sound card
        exe = _fluidsynth_bin()
        if exe:
            _prepare_native_search_path()
            fd, tmp = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            try:
                os.remove(tmp)
            except Exception:
                pass
            cmds = [
                [exe, "-ni", "-a", "file", "-q", "-g", "1.5", "-F", tmp, "-r", str(SAMPLE_RATE), sf2, mid],
                [exe, "-a", "file", "-F", tmp, "-r", str(SAMPLE_RATE), "-g", "1.5", "-ni", sf2, mid],
                [exe, "-ni", "-q", "-g", "1.5", "-F", tmp, "-r", str(SAMPLE_RATE), sf2, mid],
            ]
            for cmd in cmds:
                try:
                    r = subprocess.run(
                        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                        timeout=180,
                        **subprocess_hidden_kwargs(),
                    )
                    if r.returncode == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 128:
                        log("[fluidsynth] CLI render ok", 20)
                        return tmp
                    err = (r.stderr or b"")[-300:].decode("utf-8", "ignore")
                    log(f"[fluidsynth] CLI rc={r.returncode} {err}", 30)
                except subprocess.TimeoutExpired:
                    log("[fluidsynth] CLI timeout", 40)
                except Exception as e:
                    log(f"[fluidsynth] CLI: {e}", 30)
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except Exception:
                    pass

        # 2) pyfluidsynth (needs libfluidsynth DLL)
        try:
            with open(mid, "rb") as f:
                smf = f.read()
            pcm = render_midi_pyfluidsynth(smf, sf2)
            if pcm:
                fd, tmp = tempfile.mkstemp(suffix=".wav")
                os.close(fd)
                if _write_wav_s16(tmp, pcm):
                    log("[fluidsynth] pyfluidsynth render ok", 20)
                    return tmp
                try:
                    os.remove(tmp)
                except Exception:
                    pass
        except Exception as e:
            log(f"[fluidsynth] pyfluidsynth: {e}", 30)

        # 3) ffmpeg (only works if ffmpeg was built with a MIDI decoder)
        wav = _ffmpeg_decode_to_wav(mid)
        if wav:
            log("[fluidsynth] ffmpeg fallback ok", 20)
            return wav

        if not exe and not probe_fluidsynth():
            self.last_error = "need fluidsynth.exe (or libfluidsynth-3.dll) next to the player"
        else:
            self.last_error = "FluidSynth could not render this MIDI"
        return None

    def stop(self):
        super().stop()
        if self._tmp and os.path.exists(self._tmp):
            try:
                os.remove(self._tmp)
            except Exception:
                pass
            self._tmp = None
        if self._mid_tmp and os.path.exists(self._mid_tmp):
            try:
                os.remove(self._mid_tmp)
            except Exception:
                pass
            self._mid_tmp = None


# ---------- engine ----------
MINIAUDIO_EXT = {".mp3", ".wav", ".flac", ".ogg"}
FFMPEG_EXT = {".m4a", ".aac", ".wma", ".opus", ".alac", ".ape", ".ac3", ".mp2", ".mpga"}
OPENMPT_EXT = {
    ".mod", ".xm", ".it", ".s3m", ".mtm", ".umx", ".mo3", ".mptm", ".mpt", ".stm",
    ".669", ".far", ".ult", ".mt2", ".okt", ".ptm", ".med", ".dbm", ".digi",
    ".dmf", ".dsm", ".imf", ".j2b", ".mdl", ".psm", ".amf", ".ams", ".mmcmp",
}
MIDI_EXT = {".mid", ".midi", ".rmi", ".kar"}

# Rust playback engine (dem_audio.pyd). Optional: missing or broken means the
# miniaudio backend handles everything, exactly as before.
try:
    import dem_audio as _dem_audio
    HAS_RUST_AUDIO = True
except Exception:
    _dem_audio = None
    HAS_RUST_AUDIO = False


class RustBackend(AudioBackend):
    """cpal + symphonia in Rust. v1: local mono/stereo files, one device.

    Returns False from play() for anything it does not handle, so AudioEngine
    falls through to the miniaudio/ffmpeg backends.
    """

    def __init__(self, device_name="", on_end=None):
        self.on_end = on_end
        self.last_error = ""
        self._ended = False
        self._extras = []
        self._engine = _dem_audio.Engine()
        self._engine.set_device_name(str(device_name or ""))
        self._engine.set_volume(50)

    def set_output_format(self, rate, bits, channels):
        try:
            self._engine.set_output_format(int(rate), int(bits), int(channels))
        except Exception:
            pass

    def set_extra_devices(self, names):
        self._extras = [str(n or "") for n in (names or [])][:2]

    def play(self, filepath, start_ms=0):
        if self._extras:
            self.last_error = "rust engine is single-output"
            return False
        try:
            ok = bool(self._engine.play(filepath, int(start_ms or 0)))
        except Exception as e:
            self.last_error = f"rust engine: {e}"
            return False
        if not ok:
            self.last_error = self._engine.last_error() or "rust engine could not play"
            return False
        self._ended = False
        self.last_error = ""
        return True

    def stop(self):
        self._engine.stop()
        self._ended = False

    def pause(self):
        self._engine.pause()

    def resume(self):
        self._engine.resume()

    def is_playing(self):
        self._drain()
        return bool(self._engine.is_playing())

    def is_paused(self):
        return bool(self._engine.is_paused())

    def get_time(self):
        self._drain()
        return self._engine.get_time()

    def get_position(self):
        return float(self._engine.get_position())

    def set_position(self, ratio):
        try:
            self._engine.set_position(float(ratio))
        except Exception:
            pass

    def set_volume(self, vol_percent):
        try:
            self._engine.set_volume(int(vol_percent))
        except Exception:
            pass

    def get_level(self):
        return self._engine.get_level()

    def get_spectrum_bands(self):
        return self._engine.get_spectrum_bands()

    def stream_failed(self):
        return bool(self._engine.stream_failed())

    def free(self):
        try:
            self._engine.free()
        except Exception:
            pass

    def _drain(self):
        """End-of-track is polled, not called back: the audio thread never
        touches Python."""
        try:
            event = self._engine.poll_event()
        except Exception:
            return
        if not event:
            return
        if event == "ended":
            if not self._ended:
                self._ended = True
                if self.on_end:
                    try:
                        self.on_end()
                    except Exception as e:
                        log(f"[rust] on_end: {e}", 30)
        elif event.startswith("error:"):
            self.last_error = event[6:]
            log(f"[rust] {self.last_error}", 40)



class AudioEngine:
    def __init__(self, device_name: str = "", on_end=None):
        _prepare_native_search_path()
        self.device_name = device_name or ""
        self.on_end = on_end
        self._backend: AudioBackend | None = None
        self._backend_name = ""
        self._volume = 50
        self.last_error = ""
        self.out_rate = SAMPLE_RATE
        self.out_bits = 16
        self.out_channels = CHANNELS
        self.extra_devices = []

    def set_output_format(self, rate, bits, channels):
        self.out_rate = int(rate or SAMPLE_RATE)
        self.out_bits = int(bits or 16)
        self.out_channels = 1 if int(channels or 2) < 1 else min(32, int(channels or 2))
        if self._backend is not None and hasattr(self._backend, "set_output_format"):
            self._backend.set_output_format(self.out_rate, self.out_bits, self.out_channels)

    def set_extra_devices(self, names):
        self.extra_devices = [str(n or "") for n in (names or [])][:2]
        if self._backend is not None and hasattr(self._backend, "set_extra_devices"):
            self._backend.set_extra_devices(self.extra_devices)

    def _stamp(self, backend):
        if hasattr(backend, "set_output_format"):
            backend.set_output_format(self.out_rate, self.out_bits, self.out_channels)
        if hasattr(backend, "set_extra_devices"):
            backend.set_extra_devices(self.extra_devices)

    def stream_failed(self) -> bool:
        return bool(self._backend is not None and getattr(self._backend, "_stream_error", False))

    def set_on_end(self, cb):
        self.on_end = cb
        if self._backend is not None:
            self._backend.on_end = cb

    def set_device_name(self, name: str):
        name = NO_DEVICE if name == NO_DEVICE else (name or "")
        if name == self.device_name:
            return
        self.device_name = name
        self._discard_backend()

    def _discard_backend(self):
        if self._backend is not None:
            try:
                self._backend.free()
            except Exception:
                pass
            self._backend = None
            self._backend_name = ""

    def _make(self, kind: str) -> AudioBackend:
        kwargs = dict(device_name=self.device_name, on_end=self.on_end)
        if kind == "miniaudio":
            return MiniaudioBackend(**kwargs)
        if kind == "ffmpeg":
            return FFmpegBackend(**kwargs)
        if kind == "openmpt":
            return OpenMptBackend(**kwargs)
        if kind == "fluidsynth":
            return FluidSynthBackend(**kwargs)
        if kind == "rust":
            return RustBackend(**kwargs)
        return MiniaudioBackend(**kwargs)

    def pick_kind(self, filepath: str) -> str:
        if str(filepath).lower().startswith(("http://", "https://", "mms://", "mmsh://", "rtmp://", "rtmps://", "rtsp://")):
            return "ffmpeg"
        ext = os.path.splitext(filepath)[1].lower()
        if ext in MIDI_EXT:
            return "fluidsynth"
        if ext in OPENMPT_EXT:
            return "openmpt"
        if ext in FFMPEG_EXT:
            return "ffmpeg"
        # Rust handles the common local formats with less latency and no GIL.
        # It is single-output and mono/stereo only; anything else stays Python.
        if (ext in MINIAUDIO_EXT and HAS_RUST_AUDIO
                and not self.extra_devices and self.out_channels <= 2):
            return "rust"
        if ext in MINIAUDIO_EXT:
            return "miniaudio"
        return "ffmpeg"

    def play(self, filepath: str, start_ms: int = 0) -> bool:
        kind = self.pick_kind(filepath)
        order = [kind]
        # do NOT blindly fall back to miniaudio for tracker/midi — it cannot decode them
        if kind == "openmpt":
            order.append("ffmpeg")
        elif kind == "fluidsynth":
            pass
        elif kind == "ffmpeg":
            if not _is_stream_url(filepath):
                order.append("miniaudio")
        elif kind == "miniaudio":
            order.append("ffmpeg")
        elif kind == "rust":
            # The Rust engine is narrower on purpose; the old backends are the
            # safety net for anything it refuses.
            order.extend(["miniaudio", "ffmpeg"])
        # Same backend: reuse the already-open playback device.
        if self._backend is not None and self._backend_name == order[0]:
            try:
                self._stamp(self._backend)
                self._backend.set_volume(self._volume)
                if self._backend.play(filepath, start_ms=start_ms):
                    self.last_error = ""
                    log(f"[engine] {order[0]} playing {filepath}", 20)
                    return True
            except Exception as e:
                log(f"[engine] reuse {order[0]} failed: {e}", 30)
            self._discard_backend()
        else:
            self._discard_backend()
        errors = []
        for k in order:
            backend = self._make(k)
            self._stamp(backend)
            backend.set_volume(self._volume)
            ok = backend.play(filepath, start_ms=start_ms)
            if ok:
                self._backend = backend
                self._backend_name = k
                self.last_error = ""
                log(f"[engine] {k} playing {filepath}", 20)
                return True
            err = getattr(backend, "last_error", "") or k
            errors.append(f"{k}: {err}")
            backend.free()
        self.last_error = " | ".join(errors) if errors else "all backends failed"
        log(f"[engine] all backends failed for {filepath}: {self.last_error}", 40)
        self._backend = None
        self._backend_name = ""
        return False

    def stop(self):
        if self._backend is not None:
            try:
                self._backend.stop()
            except Exception:
                pass

    def pause(self):
        if self._backend:
            self._backend.pause()

    def resume(self):
        if self._backend:
            self._backend.resume()

    def is_playing(self):
        return bool(self._backend) and self._backend.is_playing()

    def is_paused(self):
        if not self._backend:
            return False
        fn = getattr(self._backend, "is_paused", None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                return False
        # backends without the method (miniaudio/ffmpeg) keep their flags
        return getattr(self._backend, "_paused", False) and not getattr(self._backend, "_stopped", True)

    def set_volume(self, vol_percent: int):
        self._volume = max(0, min(100, int(vol_percent)))
        if self._backend:
            self._backend.set_volume(self._volume)

    def get_time(self):
        if not self._backend:
            return -1, -1
        return self._backend.get_time()

    def get_position(self):
        if not self._backend:
            return 0.0
        return self._backend.get_position()

    def set_position(self, ratio: float):
        if self._backend:
            self._backend.set_position(ratio)

    def get_level(self):
        if not self._backend:
            return 0.0, 0.0
        return self._backend.get_level()

    def get_spectrum(self, bars=32):
        """Normalized 0..1 magnitudes for visualizers.

        Uses a real FFT of the backend's PCM chunk when numpy is available,
        otherwise spreads the three RMS bands (bass / mid / treble).
        """
        try:
            bars = max(4, min(128, int(bars)))
        except (TypeError, ValueError):
            bars = 32
        np = _numpy()
        if np is None:
            return self._spectrum_from_bands(bars, None)
        chunk = getattr(self._backend, "_pcm_chunk", None) if self._backend else None
        if chunk is None:
            return self._spectrum_from_bands(bars, np)
        try:
            arr = np.asarray(chunk, dtype=np.float32).reshape(-1)
        except Exception:
            return self._spectrum_from_bands(bars, np)
        if arr.size < 256:
            return self._spectrum_from_bands(bars, np)
        typecode = getattr(self._backend, "_samp_type", "h") or "h"
        if typecode == "B":
            arr = (arr - 128.0) / 128.0
        elif typecode == "i":
            arr = arr / 2147483648.0
        else:
            arr = arr / 32768.0
        try:
            window = np.hanning(arr.size).astype(np.float32)
            spectrum = np.abs(np.fft.rfft(arr * window))
            rate = float(getattr(self._backend, "_sample_rate", 44100) or 44100)
            freqs = np.fft.rfftfreq(arr.size, 1.0 / rate)
            edges = np.geomspace(40.0, min(16000.0, rate / 2.0 - 1), bars + 1)
            out = np.zeros(bars, dtype=np.float32)
            for i in range(bars):
                mask = (freqs >= edges[i]) & (freqs < edges[i + 1])
                if mask.any():
                    out[i] = float(spectrum[mask].mean())
            peak = float(out.max())
            if peak > 1e-9:
                out = out / peak
            out = np.power(np.clip(out, 0.0, 1.0), 0.5)
        except Exception:
            return self._spectrum_from_bands(bars, np)
        return self._smooth_spectrum(out, np)

    def _spectrum_from_bands(self, bars, np):
        b, m, t = self.get_spectrum_bands()
        if np is None:
            return [max(0.0, min(1.0, float(v) * 6.0)) for v in (b, m, t)]
        positions = np.linspace(0.0, 1.0, bars)
        out = np.interp(positions, [0.0, 0.5, 1.0], [b, m, t]).astype(np.float32)
        # the RMS bands are quiet on most material; lift them so a visualizer
        # shows something without a manual gain control, and give the curve a
        # falling profile so it reads as a spectrum instead of a solid block
        out = out * np.linspace(1.0, 0.35, bars).astype(np.float32)
        return self._smooth_spectrum(out, np)

    def _smooth_spectrum(self, values, np):
        try:
            arr = np.asarray(values, dtype=np.float32)
            peak = float(np.max(arr)) if arr.size else 0.0
            held = max(peak, float(getattr(self, "_spectrum_peak", 0.0)) * 0.92)
            self._spectrum_peak = held
            norm = np.clip(arr / max(1e-6, held), 0.0, 1.0) ** 0.8
            old = getattr(self, "_spectrum_cache", None)
            if old is None or old.size != norm.size:
                smoothed = norm
            else:
                smoothed = old * 0.55 + norm * 0.45
            self._spectrum_cache = smoothed
            return [float(v) for v in smoothed]
        except Exception:
            return [float(v) for v in values]

    def get_spectrum_bands(self):
        if not self._backend or not hasattr(self._backend, "get_spectrum_bands"):
            return (0.0, 0.0, 0.0)
        return self._backend.get_spectrum_bands()

    @property
    def current_name(self):
        return self._backend_name

    def free(self):
        self._discard_backend()

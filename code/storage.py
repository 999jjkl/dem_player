# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 999jjkl
"""storage.py — settings / playlist / history / cache as .dpj, plus legacy migrate."""
from __future__ import annotations

import json
import os
import re
import shutil

from core import (
    APP_VERSION,
    TIME_FORMAT_MM_SS,
    TIME_FORMAT_MM_SS_CC,
    app_dir,
    data_path,
    log,
)

SETTINGS_FILE = data_path("settings.dpj")
PLAYLIST_FILE = data_path("play_list.dpj")
HISTORY_FILE = data_path("play_history.dpj")
CACHE_FILE = data_path("cache.dpj")

BACKGROUND_DIR = os.path.join(app_dir(), "Background")
CUSTOM_BACKGROUND_FILENAME = "custom_background.png"
BG_MAX_BYTES = 5 * 1024 * 1024
BG_MAX_DIM = 3840

# legacy names (app root and data/)
_LEGACY = [
    os.path.join(app_dir(), "settings.dpst"),
    os.path.join(app_dir(), "play_list.dppls"),
    os.path.join(app_dir(), "play_history_counts.dpphc"),
    os.path.join(app_dir(), "cache.dpch"),
    data_path("settings.dpst"),
    data_path("play_list.dppls"),
    data_path("play_history_counts.dpphc"),
    data_path("cache.dpch"),
]

OLD_CACHE_JSON = os.path.join(app_dir(), "Cache.json")
OLD_CACHE_ALT = os.path.join(app_dir(), "Cache_old2.json")
OLD_DATA_JSON = os.path.join(app_dir(), "data.json")
OLD_DATA_JSON_ALT = os.path.join(app_dir(), "data_old2.json")
OLD_DATA_TXT = os.path.join(app_dir(), "data.txt")
OLD_DATA_TXT_ALT = os.path.join(app_dir(), "data_old2.txt")
OLD_LIST_TXT = os.path.join(app_dir(), "list.txt")
OLD_LIST_TXT_ALT = os.path.join(app_dir(), "list_old2.txt")
OLD_LOVE_TXT = os.path.join(app_dir(), "love.txt")
OLD_LOVE_TXT_ALT = os.path.join(app_dir(), "love_old2.txt")

DEFAULT_SETTINGS = {
    "version": APP_VERSION,
    "theme_index": 0,
    "show_play_counts": True,
    "log_enabled": True,
    "log_level": 20,
    "show_duration": True,
    "audio_level_mode": "all",
    "show_cover_art": True,
    "show_audio_level": False,
    "audio_level_source": "file",
    "loop_mode": 0,
    "volume": 50,
    "window_mode": 0,
    "background_mode": "aero",
    "aero_opacity": 40,
    "custom_background_path": "",
    "always_on_top": False,
    "allow_screensaver": False,
    "time_format": TIME_FORMAT_MM_SS_CC,
    "output_device": "",
    "out_rate": 44100,
    "out_bits": 16,
    "out_channels": 2,
    "out_layout": "2.0",
    "output_device_2": "__none__",
    "output_device_3": "__none__",
    "output_routes_v2": True,
    "show_track_meta": True,
    "show_advanced_audio": False,
    "engine_mode": "auto",
    "custom_themes": [],
    "ui_style": "classic",
}


def _safe_read_json(path):
    if not os.path.exists(path):
        return None
    for enc in ("utf-8-sig", "utf-8", "gbk", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as f:
                data = json.load(f)
            if enc != "utf-8-sig":
                log(f"[Data] Read {path} using {enc}", 20)
            return data
        except UnicodeDecodeError:
            continue
        except json.JSONDecodeError as e:
            log(f"[Data] JSON parse error in {path}: {e}", 40)
            return None
        except Exception as e:
            log(f"[Data] Failed to read {path}: {e}", 40)
            return None
    log(f"[Data] Could not decode {path}", 40)
    return None


# ---------- stored paths ----------
# A path is stored as "@<index>/<path inside source_paths[index]>". The source
# folders themselves stay absolute (they are the anchor); everything under them
# follows if the folder is moved and the source is edited in Settings.
# Anything outside every source stays absolute, and absolute paths are still
# accepted on load, so old files keep working.
REL_PREFIX = "@"

# Stream URLs are not files: they must never be run through abspath/relpath.
_URL_SCHEMES = (
    "http://", "https://", "mms://", "mmsh://", "rtmp://", "rtmps://", "rtsp://",
)


def _is_url(text):
    return str(text or "").lower().startswith(_URL_SCHEMES)


def _norm_key(path):
    try:
        return os.path.normcase(os.path.normpath(str(path)))
    except Exception:
        return str(path)


def encode_stored_path(path, roots):
    text = str(path or "")
    if not text or _is_url(text) or _is_encoded(text):
        return text
    try:
        full = os.path.abspath(text)
    except Exception:
        return text
    best = None
    for i, root in enumerate(roots or []):
        root = str(root or "").strip()
        if not root:
            continue
        try:
            base = os.path.abspath(root)
        except Exception:
            continue
        try:
            rel = os.path.relpath(full, base)
        except ValueError:
            continue            # different drive on Windows
        if rel.startswith(".."):
            continue
        if rel == os.curdir:
            rel = ""            # the source folder itself (cache keys)
        if best is None or len(base) > best[0]:
            best = (len(base), i, rel)
    if best is None:
        return text             # not under any source: keep it absolute
    _, index, rel = best
    return f"{REL_PREFIX}{index}/" + rel.replace(os.sep, "/")


def decode_stored_path(stored, roots):
    text = str(stored or "")
    if not _is_encoded(text):
        return text
    head, _, rest = text.partition("/")
    index = head[len(REL_PREFIX):]
    if not index.isdigit():
        return text
    roots = roots or []
    i = int(index)
    if i < 0 or i >= len(roots) or not roots[i]:
        return ""               # that source is gone: drop the entry
    return os.path.normpath(os.path.join(str(roots[i]), rest.replace("/", os.sep)))


def _is_encoded(text):
    if not text.startswith(REL_PREFIX):
        return False
    head = text.partition("/")[0]
    return len(head) > 1 and head[1:].isdigit() and "/" in text


def encode_cache_key(key, roots):
    text = str(key or "")
    trailing = text.endswith(("/", "\\"))
    enc = encode_stored_path(text.rstrip("/\\"), roots)
    if trailing and not enc.endswith("/"):
        enc += "/"
    return enc


def decode_cache_key(key, roots):
    text = str(key or "")
    trailing = text.endswith("/")
    dec = decode_stored_path(text, roots)
    if dec and trailing and not dec.endswith(("/", "\\")):
        dec += "/"
    return dec


def _safe_write_json(path, payload, compact=False):
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            if compact:
                # cache.dpj holds one entry per file. Indented JSON made it many
                # times bigger and slow to write on every 5 s flush.
                json.dump(payload, f, separators=(",", ":"), ensure_ascii=False)
            else:
                json.dump(payload, f, indent=4, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception as e:
        log(f"[Data] Failed to write {path}: {e}", 40)
        return False


def _rename_with_fallback(src, dst):
    if not os.path.exists(src):
        return False
    final = dst
    if os.path.exists(final):
        i = 2
        while os.path.exists(f"{dst}.{i}"):
            i += 1
        final = f"{dst}.{i}"
    try:
        os.rename(src, final)
        log(f"[Migrate] Renamed {src} -> {final}", 20)
        return True
    except Exception as e:
        log(f"[Migrate] Failed to rename {src}: {e}", 30)
        return False


def load_settings():
    data = _safe_read_json(SETTINGS_FILE)
    if not isinstance(data, dict):
        return dict(DEFAULT_SETTINGS)
    had_layout = "out_layout" in data
    had_routes = "output_routes_v2" in data
    old_count = data.get("output_count", 1)
    for k, v in DEFAULT_SETTINGS.items():
        if k not in data:
            data[k] = v
    if data.get("engine_mode") in ("vlc", "bass", "normal", None):
        data["engine_mode"] = "auto"
    if not data.get("output_device"):
        data["output_device"] = data.get("vlc_device") or data.get("bass_device") or ""
    data["version"] = APP_VERSION
    if data.get("time_format") not in (TIME_FORMAT_MM_SS, TIME_FORMAT_MM_SS_CC):
        data["time_format"] = TIME_FORMAT_MM_SS_CC
    # transparent (see-through) and aero (frosted) are different modes.
    if data.get("background_mode") not in ("transparent", "aero", "solid", "image"):
        data["background_mode"] = "aero"
    if data.get("loop_mode") not in (0, 1, 2, 3):
        data["loop_mode"] = 0
    try:
        data["aero_opacity"] = max(0, min(100, int(data.get("aero_opacity", 40))))
    except (TypeError, ValueError):
        data["aero_opacity"] = 40
    data["allow_screensaver"] = bool(data.get("allow_screensaver", False))
    data["custom_themes"] = _clean_custom_themes(data.get("custom_themes"))
    try:
        rate = int(data.get("out_rate", 44100))
    except (TypeError, ValueError):
        rate = 44100
    if rate not in (8000, 11025, 16000, 22050, 32000, 44100, 48000, 88200, 96000, 176400, 192000):
        rate = 44100
    data["out_rate"] = rate
    try:
        bits = int(data.get("out_bits", 16))
    except (TypeError, ValueError):
        bits = 16
    if bits not in (8, 16, 32):
        bits = 16
    data["out_bits"] = bits
    layouts = {
        "1.0": 1, "2.0": 2, "2.1": 3, "3.0": 3, "3.1": 4, "4.0": 4, "4.1": 5,
        "5.1": 6, "5.2": 7, "7.2": 9, "7.1": 8, "5.1.2": 8, "5.1.4": 10,
        "7.1.2": 10, "7.1.4": 12, "9.1.6": 16, "11.1.4+": 32,
    }
    layout = str(data.get("out_layout") or "") if had_layout else ""
    if layout not in layouts:
        try:
            old_ch = int(data.get("out_channels", 2))
        except (TypeError, ValueError):
            old_ch = 2
        layout = "1.0" if old_ch <= 1 else "2.0"
    data["out_layout"] = layout
    data["out_channels"] = layouts[layout]
    no_dev = "__none__"
    if not had_routes:
        try:
            count = int(old_count)
        except (TypeError, ValueError):
            count = 1
        if count < 2:
            data["output_device_2"] = no_dev
        else:
            data["output_device_2"] = str(data.get("output_device_2") or "")
        if count < 3:
            data["output_device_3"] = no_dev
        else:
            data["output_device_3"] = str(data.get("output_device_3") or "")
        data["output_routes_v2"] = True
    else:
        d2 = data.get("output_device_2", no_dev)
        d3 = data.get("output_device_3", no_dev)
        data["output_device_2"] = no_dev if d2 is None else str(d2)
        data["output_device_3"] = no_dev if d3 is None else str(d3)
    data.pop("output_count", None)
    data["show_track_meta"] = bool(data.get("show_track_meta", True))
    if data.get("ui_style") == "modern":
        data["ui_style"] = "groove"
    if data.get("ui_style") not in ("classic", "groove"):
        data["ui_style"] = "classic"
    return data


def _clean_custom_themes(raw):
    out = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:32]
        bg = _norm_hex(item.get("bg"))
        accent = _norm_hex(item.get("accent"))
        if not name or not bg or not accent:
            continue
        out.append({"name": name, "bg": bg, "accent": accent})
        if len(out) >= 24:
            break
    return out


def _norm_hex(value):
    s = str(value or "").strip()
    if not s.startswith("#"):
        s = "#" + s
    if len(s) == 7 and all(ch in "0123456789abcdefABCDEF" for ch in s[1:]):
        return s.upper()
    return ""


def _hex6(value):
    return bool(_norm_hex(value))


def save_settings(settings):
    settings = dict(settings)
    settings["version"] = APP_VERSION
    return _safe_write_json(SETTINGS_FILE, settings)


def load_playlist_data():
    data = _safe_read_json(PLAYLIST_FILE)
    if not isinstance(data, dict):
        return {"source_paths": [], "favorites": {}, "skip_paths": []}

    source_paths = data.get("source_paths")
    if source_paths is None:
        source_paths = data.get("list", [])
        if source_paths:
            log("[Data] play_list uses legacy key 'list' -> source_paths", 20)

    favorites = data.get("favorites")
    if favorites is None:
        favorites = data.get("love_lists", {})
        if favorites:
            log("[Data] play_list uses legacy key 'love_lists' -> favorites", 20)

    skips = data.get("skip_paths") or []
    if not isinstance(skips, list):
        skips = []
    skips = [str(p) for p in skips if isinstance(p, str) and p][:4000]

    if not isinstance(source_paths, list):
        source_paths = []
    if not isinstance(favorites, dict):
        favorites = {}
    roots = [p for p in source_paths if isinstance(p, str) and p]
    clean_favs = {}
    for lid, paths in favorites.items():
        if not isinstance(lid, str) or not isinstance(paths, list):
            continue
        clean = []
        for p in paths:
            if not isinstance(p, str) or not p:
                continue
            value = decode_stored_path(p, roots)
            if value:
                clean.append(value)
        if clean:
            clean_favs[lid] = clean

    clean_skips = []
    for p in skips:
        value = decode_stored_path(p, roots)
        if value:
            clean_skips.append(value)

    return {
        "source_paths": [p for p in source_paths if isinstance(p, str)],
        "favorites": clean_favs,
        "skip_paths": clean_skips,
    }


def save_playlist_data(source_paths, favorites, skip_paths=None):
    roots = [p for p in (source_paths or []) if isinstance(p, str) and p]
    skips = skip_paths or []
    if not isinstance(skips, list):
        skips = []
    encoded_favs = {}
    for lid, paths in (favorites or {}).items():
        if not isinstance(lid, str) or not isinstance(paths, list):
            continue
        encoded_favs[lid] = [
            encode_stored_path(p, roots) for p in paths if isinstance(p, str) and p
        ]
    return _safe_write_json(PLAYLIST_FILE, {
        "version": APP_VERSION,
        "source_paths": source_paths,
        "favorites": encoded_favs,
        "skip_paths": [
            encode_stored_path(p, roots) for p in skips if isinstance(p, str) and p
        ][:4000],
    })


def load_history_data(source_paths=None):
    data = _safe_read_json(HISTORY_FILE)
    if not isinstance(data, dict):
        return {"history": [], "play_counts": {}}
    history = data.get("history")
    if not isinstance(history, list):
        history = []
    counts = data.get("play_counts")
    if not isinstance(counts, dict):
        counts = {}
    roots = None if source_paths is None else [
        p for p in source_paths if isinstance(p, str) and p
    ]

    def decode(path):
        if not isinstance(path, str) or not path:
            return ""
        if roots is None:
            return path
        return decode_stored_path(path, roots)

    clean_history = []
    for p in history:
        value = decode(p)
        if value:
            clean_history.append(value)

    # A hand-edited or half-written file used to crash the first play with
    # AttributeError, because main.py calls .get() on this dict.
    clean_counts = {}
    for key, value in counts.items():
        if not isinstance(key, str):
            continue
        decoded = decode(key)
        if not decoded:
            continue
        try:
            clean_counts[decoded] = max(0, int(value))
        except (TypeError, ValueError):
            continue
    return {
        "history": clean_history[:100],
        "play_counts": clean_counts,
    }


def save_history_data(history_paths, play_counts, source_paths=None):
    roots = None if source_paths is None else [
        p for p in source_paths if isinstance(p, str) and p
    ]

    def encode(path):
        return encode_stored_path(path, roots) if roots is not None else path

    # Two absolute keys that differ only in separators ("D:\x" / "D:/x") become
    # the same relative key, so add the counts instead of losing one of them.
    encoded_counts = {}
    for key, value in (play_counts or {}).items():
        encoded = encode(key)
        try:
            encoded_counts[encoded] = encoded_counts.get(encoded, 0) + int(value)
        except (TypeError, ValueError):
            encoded_counts[encoded] = encoded_counts.get(encoded, 0)
    return _safe_write_json(HISTORY_FILE, {
        "version": APP_VERSION,
        "history": [encode(p) for p in (history_paths or [])[:100]],
        "play_counts": encoded_counts,
    })


def _merge_cache_payload(prev, payload):
    """Two cache entries for the same folder: union their file lists."""
    if not isinstance(prev, dict) or not isinstance(payload, dict):
        return payload
    files = {}
    for item in (prev.get("files") or []):
        if isinstance(item, dict) and item.get("filename"):
            files[item["filename"]] = item
    for item in (payload.get("files") or []):
        if isinstance(item, dict) and item.get("filename"):
            files.setdefault(item["filename"], item)
    merged = dict(prev)
    merged.update(payload)
    merged["files"] = list(files.values())
    return merged


def _map_cache_keys(cache_dict, source_paths, decode):
    if source_paths is None or not isinstance(cache_dict, dict):
        return cache_dict
    roots = [p for p in source_paths if isinstance(p, str) and p]
    out = {}
    for key, payload in cache_dict.items():
        if not isinstance(key, str):
            continue
        if decode:
            mapped = decode_cache_key(key, roots)
        else:
            mapped = encode_cache_key(key, roots)
        if not mapped:
            continue
        if mapped in out:
            out[mapped] = _merge_cache_payload(out[mapped], payload)
        else:
            out[mapped] = payload
    return out


def load_cache(source_paths=None):
    data = _safe_read_json(CACHE_FILE)
    if isinstance(data, dict):
        return _map_cache_keys(data, source_paths, True)
    for fallback in (OLD_CACHE_JSON, OLD_CACHE_ALT, os.path.join(app_dir(), "cache.dpch")):
        data = _safe_read_json(fallback)
        if isinstance(data, dict):
            log(f"[Migrate] Loaded cache from {fallback}", 20)
            save_cache(data, source_paths)
            return _map_cache_keys(data, source_paths, True)
    return {}


def save_cache(cache_dict, source_paths=None):
    data = _map_cache_keys(cache_dict, source_paths, False)
    return _safe_write_json(CACHE_FILE, data, compact=True)


# ---------- one-time absolute -> relative rewrite ----------
def _iter_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_strings(item)
    elif isinstance(obj, dict):
        for key, value in obj.items():
            yield from _iter_strings(key)
            yield from _iter_strings(value)


def _has_absolute_paths(obj):
    for text in _iter_strings(obj):
        if not text or _is_encoded(text):
            continue
        try:
            if os.path.isabs(text):
                return True
        except Exception:
            continue
    return False


def _has_encodable_paths(obj, roots, cache_keys=False):
    """True when at least one stored path could become relative.

    Paths outside every source stay absolute on purpose, so plain
    "_has_absolute_paths" would make the migration run on every startup.
    """
    for text in _iter_strings(obj):
        if not text or _is_encoded(text):
            continue
        encoded = (
            encode_cache_key(text, roots) if cache_keys
            else encode_stored_path(text, roots)
        )
        if encoded != text:
            return True
    return False


def _playlist_signature(data):
    return (
        tuple(sorted(_norm_key(p) for p in data["source_paths"])),
        tuple(sorted((lid, tuple(_norm_key(p) for p in paths))
                     for lid, paths in data["favorites"].items())),
        tuple(sorted(_norm_key(p) for p in data["skip_paths"])),
    )


def _history_signature(data):
    # Counts are summed per normalised path: the old files can hold "D:\x" and
    # "D:/x" for the same file, and they collapse into one relative key.
    merged = {}
    for key, value in data["play_counts"].items():
        norm = _norm_key(key)
        merged[norm] = merged.get(norm, 0) + int(value)
    return (
        tuple(sorted(_norm_key(p) for p in data["history"])),
        tuple(sorted(merged.items())),
    )


def _cache_signature(data):
    # Same idea for cache folders: merge by normalised key, union the filenames.
    merged = {}
    for key, payload in data.items():
        norm = _norm_key(key)
        bucket = merged.setdefault(norm, set())
        if isinstance(payload, dict):
            for item in (payload.get("files") or []):
                if isinstance(item, dict) and item.get("filename"):
                    bucket.add(item["filename"])
    return (
        tuple(sorted(merged)),
        sum(len(v) for v in merged.values()),
    )


def _migrate_file(name, path, loader, saver, signature):
    """read old -> write relative -> read back -> compare -> drop the old file."""
    backup = path + ".abs.bak"
    try:
        shutil.copy2(path, backup)
    except OSError as e:
        log(f"[Paths] cannot back up {path}: {e}", 30)
        return None

    before = signature(loader())
    current = loader()
    saver(current)
    after = signature(loader())
    if before != after:
        # Put the original back; a failed conversion must never lose entries.
        try:
            shutil.move(backup, path)
        except OSError as e:
            log(f"[Paths] restore {path} failed: {e}", 40)
        log(f"[Paths] {name}: verification failed, kept the absolute paths", 40)
        return None

    # Verified: the backup is the old absolute-path file, so remove it.
    try:
        os.remove(backup)
    except OSError:
        pass
    log(f"[Paths] {name}: stored as relative paths", 20)
    return name


def migrate_to_relative_paths(source_paths):
    """Rewrite play_list / play_history / cache once, verifying each step.

    Returns the names that were converted. The source folders themselves stay
    absolute: they are the anchor every relative path is resolved against.
    """
    roots = [p for p in (source_paths or []) if isinstance(p, str) and p]
    if not roots:
        return []
    converted = []

    raw = _safe_read_json(PLAYLIST_FILE)
    if isinstance(raw, dict) and (
        _has_encodable_paths(raw.get("favorites"), roots)
        or _has_encodable_paths(raw.get("skip_paths"), roots)
    ):
        name = _migrate_file(
            "play_list", PLAYLIST_FILE,
            loader=load_playlist_data,
            saver=lambda d: save_playlist_data(
                d["source_paths"], d["favorites"], d["skip_paths"]),
            signature=_playlist_signature,
        )
        if name:
            converted.append(name)

    raw = _safe_read_json(HISTORY_FILE)
    if isinstance(raw, dict) and (
        _has_encodable_paths(raw.get("history"), roots)
        or _has_encodable_paths(raw.get("play_counts"), roots)
    ):
        name = _migrate_file(
            "play_history", HISTORY_FILE,
            loader=lambda: load_history_data(roots),
            saver=lambda d: save_history_data(d["history"], d["play_counts"], roots),
            signature=_history_signature,
        )
        if name:
            converted.append(name)

    raw = _safe_read_json(CACHE_FILE)
    if isinstance(raw, dict) and _has_encodable_paths(list(raw.keys()), roots, cache_keys=True):
        name = _migrate_file(
            "cache", CACHE_FILE,
            loader=lambda: load_cache(roots),
            saver=lambda d: save_cache(d, roots),
            signature=_cache_signature,
        )
        if name:
            converted.append(name)

    return converted


def _parse_old_data_txt_path(path):
    source_paths = []
    favorites = {}
    history_paths = []
    try:
        with open(path, "r", encoding="utf-8-sig", errors="ignore") as f:
            lines = f.readlines()
    except Exception as e:
        log(f"[Migrate] Cannot read {path}: {e}", 30)
        return source_paths, favorites, history_paths

    current_section = None
    current_items = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("list = ["):
            start = line.index("[") + 1
            end = line.index("]")
            source_paths = [p.strip() for p in line[start:end].split("|") if p.strip()]
            current_section = None
            continue
        m = re.match(r"love_list(\d{3}) = \[", line)
        if m:
            current_section = m.group(1)
            current_items = []
            if line.rstrip().endswith("]"):
                inner = line[line.index("[") + 1:line.rindex("]")]
                paths = [p.strip().rstrip("|") for p in inner.split("\n") if p.strip()]
                favorites[current_section] = [p for p in paths if p]
                current_section = None
            continue
        if line.startswith("history = ["):
            current_section = "history"
            current_items = []
            if line.rstrip().endswith("]"):
                inner = line[line.index("[") + 1:line.rindex("]")]
                paths = [p.strip().rstrip("|") for p in inner.split("\n") if p.strip()]
                history_paths = [p for p in paths if p]
                current_section = None
            continue
        if current_section:
            if line == "]":
                if current_section == "history":
                    history_paths = current_items
                else:
                    favorites[current_section] = current_items
                current_section = None
                current_items = []
            else:
                p = line.rstrip("|").strip()
                if p:
                    current_items.append(p)
    return source_paths, favorites, history_paths


def _parse_legacy_txt_paths(list_path, love_path):
    source_paths = []
    favorites = {}
    if list_path and os.path.exists(list_path):
        with open(list_path, "r", encoding="utf-8-sig", errors="ignore") as f:
            for line in f:
                line = line.strip().rstrip(",").strip()
                if line:
                    source_paths.append(line)
    if love_path and os.path.exists(love_path):
        love_paths = []
        with open(love_path, "r", encoding="utf-8-sig", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if line:
                    love_paths.append(line)
        if love_paths:
            favorites["001"] = love_paths
    return source_paths, favorites, []


def migrate_old_files_if_needed():
    log(f"[Migrate] app_dir = {app_dir()}", 20)
    log(f"[Migrate] SETTINGS_FILE = {SETTINGS_FILE}", 20)

    new_settings_exists = os.path.exists(SETTINGS_FILE)
    new_playlist_exists = os.path.exists(PLAYLIST_FILE)
    new_history_exists = os.path.exists(HISTORY_FILE)

    # copy leftover .dpst / .dppls sitting next to the exe (or in data/) into data/*.dpj
    mapping = {
        "settings.dpst": SETTINGS_FILE,
        "play_list.dppls": PLAYLIST_FILE,
        "play_history_counts.dpphc": HISTORY_FILE,
        "cache.dpch": CACHE_FILE,
    }
    for old_name, new_path in mapping.items():
        for candidate in (
            os.path.join(app_dir(), old_name),
            os.path.join(app_dir(), "data", old_name),
        ):
            if not os.path.exists(candidate):
                continue
            if not os.path.exists(new_path):
                data = _safe_read_json(candidate)
                if isinstance(data, dict):
                    _safe_write_json(new_path, data)
                    log(f"[Migrate] {candidate} -> {new_path}", 20)
            _rename_with_fallback(candidate, candidate + ".bak")

    new_settings_exists = os.path.exists(SETTINGS_FILE)
    new_playlist_exists = os.path.exists(PLAYLIST_FILE)
    new_history_exists = os.path.exists(HISTORY_FILE)
    if new_settings_exists and new_playlist_exists and new_history_exists:
        log("[Migrate] All primary data files exist", 20)
        return load_settings()

    old_data = None
    for candidate in (OLD_DATA_JSON, OLD_DATA_JSON_ALT):
        if os.path.exists(candidate):
            d = _safe_read_json(candidate)
            if isinstance(d, dict):
                old_data = d
                log(f"[Migrate] Loaded old data from {candidate}", 20)
                break

    legacy_sources, legacy_favorites, legacy_hist = [], {}, []
    if old_data is None:
        for candidate in (OLD_DATA_TXT, OLD_DATA_TXT_ALT):
            if os.path.exists(candidate):
                legacy_sources, legacy_favorites, legacy_hist = _parse_old_data_txt_path(candidate)
                if legacy_sources or legacy_favorites or legacy_hist:
                    log(f"[Migrate] Loaded legacy data from {candidate}", 20)
                    break
        if not legacy_sources and not legacy_favorites:
            list_src = next((c for c in (OLD_LIST_TXT, OLD_LIST_TXT_ALT) if os.path.exists(c)), None)
            love_src = next((c for c in (OLD_LOVE_TXT, OLD_LOVE_TXT_ALT) if os.path.exists(c)), None)
            if list_src or love_src:
                legacy_sources, legacy_favorites, legacy_hist = _parse_legacy_txt_paths(list_src, love_src)

    if old_data:
        source_paths = old_data.get("list", []) or []
        favorites = old_data.get("love_lists", {}) or {}
        history_paths = old_data.get("history", []) or []
        play_counts = old_data.get("play_counts", {}) or {}
        settings = dict(DEFAULT_SETTINGS)
        for key in DEFAULT_SETTINGS:
            if key in old_data:
                settings[key] = old_data[key]
        settings["engine_mode"] = "auto"
        settings["output_device"] = old_data.get("output_device") or old_data.get("vlc_device") or ""
    else:
        source_paths = legacy_sources
        favorites = legacy_favorites
        history_paths = legacy_hist
        play_counts = {}
        settings = dict(DEFAULT_SETTINGS)

    if not new_settings_exists:
        save_settings(settings)
    if not new_playlist_exists:
        save_playlist_data(source_paths, favorites)
    if not new_history_exists:
        save_history_data(history_paths, play_counts)

    for old_name in (OLD_DATA_JSON, OLD_DATA_TXT, OLD_LIST_TXT, OLD_LOVE_TXT):
        if os.path.exists(old_name):
            if old_name.endswith(".json"):
                new_name = old_name.replace(".json", "_old2.json")
            else:
                new_name = old_name.replace(".txt", "_old2.txt")
            _rename_with_fallback(old_name, new_name)

    return load_settings()

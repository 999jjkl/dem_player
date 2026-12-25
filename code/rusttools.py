# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 999jjkl
"""rusttools.py — the Rust helper (`dem_tools.exe`) with a Python fallback.

dem_tools does the file work that used to sit on the UI thread: bulk duration
probing across every core, folder scanning, CUE and M3U parsing. If the exe is
missing (or fails), every function here falls back to core.py, so the player
never depends on Rust being built.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading

from core import (
    log,
    parse_cue_file,
    parse_m3u,
    probe_file_duration_ms,
    resource_path,
    subprocess_hidden_kwargs,
)

_EXE_NAME = "dem_tools.exe"
_exe_cache = None
_broken = False


def exe_path() -> str | None:
    global _exe_cache
    if _exe_cache is None:
        cand = resource_path(_EXE_NAME)
        _exe_cache = cand if os.path.isfile(cand) else ""
    return _exe_cache or None


def available() -> bool:
    return (not _broken) and exe_path() is not None


def version() -> str:
    exe = exe_path()
    if not exe:
        return ""
    try:
        r = subprocess.run([exe, "version"], capture_output=True, timeout=10,
                           **subprocess_hidden_kwargs())
        return r.stdout.decode("utf-8", "replace").strip()
    except Exception:
        return ""


def _fail(what, err):
    """Mark the exe unusable for this session and fall back to Python."""
    global _broken
    if not _broken:
        _broken = True
        log(f"[rust] {what} failed, using the Python fallback: {err}", 30)


def _parse_lines(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _run_json(args, timeout=120):
    exe = exe_path()
    if not exe:
        return None
    try:
        r = subprocess.run([exe, *args], capture_output=True, timeout=timeout,
                           **subprocess_hidden_kwargs())
        if r.returncode != 0:
            _fail(f"dem_tools {args[0]}", (r.stderr or b"").decode("utf-8", "replace")[:200])
            return None
        return json.loads(r.stdout.decode("utf-8", "replace") or "[]")
    except Exception as e:
        _fail(f"dem_tools {args[0]}", e)
        return None


def probe_many(paths, on_result=None, cancel=None):
    """Probe durations in parallel. Returns {path: duration_ms} or None to fall back.

    on_result(item) is called per finished file, where item is the JSON dict
    (path / duration_ms / ok). Files the tool cannot read are simply absent.
    """
    paths = [p for p in (paths or []) if p]
    if not paths or not available():
        return None

    exe = exe_path()
    try:
        proc = subprocess.Popen(
            [exe, "probe", "--stdin"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            **subprocess_hidden_kwargs(),
        )
    except Exception as e:
        _fail("start probe", e)
        return None

    # Feed paths from another thread: a big list would fill the 64 KB stdin pipe
    # while the child blocks on its own full stdout pipe.
    def feed():
        try:
            for p in paths:
                if cancel is not None and cancel():
                    break
                proc.stdin.write((str(p) + "\n").encode("utf-8"))
            proc.stdin.close()
        except Exception:
            pass

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()

    results = {}
    try:
        for raw in proc.stdout:
            if cancel is not None and cancel():
                break
            try:
                item = json.loads(raw.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                continue
            p = item.get("path")
            if not p:
                continue
            ms = int(item.get("duration_ms") or -1)
            if item.get("ok") and ms > 0:
                results[p] = ms
            if on_result is not None:
                try:
                    on_result(item)
                except Exception:
                    pass
    finally:
        if cancel is not None and cancel():
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        writer.join(1)
    return results


def scan_folder(folder, exts, recursive=False):
    """Folder listing + probing in one call. Returns [(path, duration_ms)] or None."""
    if not folder or not available():
        return None
    args = ["scan", folder]
    if recursive:
        args.append("--recursive")
    if exts:
        args += ["--ext", ",".join(e.lstrip(".").lower() for e in exts)]
    data = _run_json(args, timeout=900)
    if data is None:
        return None
    return [(d.get("path"), int(d.get("duration_ms") or -1)) for d in data if d.get("path")]


def parse_cue(path):
    data = _run_json(["cue", path])
    if not isinstance(data, list):
        return parse_cue_file(path)
    return data


def parse_m3u(path):
    data = _run_json(["m3u", path])
    if not isinstance(data, list):
        return parse_m3u(path)
    return [str(x) for x in data]


def probe_one(path):
    """Single file. The Python probe is faster than starting a process."""
    return probe_file_duration_ms(path)

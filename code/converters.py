# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 999jjkl
"""converters.py — Furnace / ASAP / ZXTune / PC-98 MML → WAV, plus ConversionThread."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from core import log, resource_path, same_path, subprocess_hidden_kwargs

try:
    from PySide6.QtCore import QThread, Signal
except ImportError:
    QThread = object  # type: ignore
    class Signal:  # type: ignore
        def __init__(self, *a):
            pass
        def emit(self, *a):
            pass
        def connect(self, *a):
            pass


_tls = threading.local()


def _cancelled() -> bool:
    fn = getattr(_tls, "cancel", None)
    try:
        return bool(fn and fn())
    except Exception:
        return False


def _kill_tree(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                **subprocess_hidden_kwargs(),
            )
            return
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


def _run(cmd, cwd=None, timeout=180, env=None) -> bool:
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            cwd=cwd,
            env=env,
            **subprocess_hidden_kwargs(),
        )
    except Exception as e:
        log(f"[conv] {cmd[0] if cmd else '?'}: {e}", 40)
        return False
    deadline = time.monotonic() + max(1, int(timeout or 180))
    out = b""
    err = b""
    while True:
        if _cancelled():
            _kill_tree(proc)
            log(f"[conv] cancelled {os.path.basename(cmd[0])}", 20)
            return False
        try:
            out, err = proc.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                _kill_tree(proc)
                log(f"[conv] timeout {os.path.basename(cmd[0])}", 30)
                return False
    if proc.returncode != 0:
        text = ((err or b"") + (out or b""))[-400:].decode("utf-8", "replace")
        code = proc.returncode & 0xFFFFFFFF
        log(f"[conv] rc={proc.returncode} (0x{code:08X}) "
            f"{os.path.basename(cmd[0])} {cmd[1:]} {text}", 30)
        return False
    return True


def _tool_env(exe, chip=True):
    """PATH for the player folder. Real-chip DLLs stay off PATH unless chip=True.

    DOTNET_ROLL_FORWARD lets a netcoreapp3.1 compiler run on .NET 6/8.
    """
    env = os.environ.copy()
    base = os.path.dirname(os.path.abspath(exe))
    parts = [base]
    lib = os.path.join(base, "lib")
    if chip and os.path.isdir(lib):
        parts.append(lib)
    env["PATH"] = os.pathsep.join(parts + [env.get("PATH", "")])
    env["PMD"] = base
    env["DOTNET_ROLL_FORWARD"] = "Major"
    env["DOTNET_ROLL_FORWARD_ON_NO_CANDIDATE_FX"] = "2"
    return env


def _restore_parked_dlls(player_dir):
    """Undo a park left behind by an older build that was killed mid-render."""
    for folder in (player_dir, os.path.join(player_dir, "lib")):
        if not folder or not os.path.isdir(folder):
            continue
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if not name.lower().endswith(".demoff"):
                continue
            src = os.path.join(folder, name)
            dest = src[:-len(".demoff")]
            try:
                if os.path.isfile(dest):
                    os.remove(src)
                    continue
                os.replace(src, dest)
                log(f"[MML] restored {name}", 30)
            except OSError as e:
                log(f"[MML] restore {os.path.basename(dest)}: {e}", 30)


def _chip_wrap_is_debug(path):
    """The debug C++/CLI build needs MSVCP140D / VCRUNTIME140D / ucrtbased.

    Those are Visual Studio-only debug runtimes and are not redistributable, so a
    player that links them dies with "The specified module could not be found"
    (0x8007007E) on every machine without Visual Studio.
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return False
    return b"VCRUNTIME140D.dll" in data or b"MSVCP140D.dll" in data


def _use_release_chip_wrap(player_dir):
    """Swap a debug RealChipCtlWrap64.dll for the release build shipped in the repo."""
    dest = os.path.join(player_dir, "RealChipCtlWrap64.dll")
    if not os.path.isfile(dest) or not _chip_wrap_is_debug(dest):
        return False
    for rel in (os.path.join("bin2", "mml2vgmIDEx64", "RealChipCtlWrap64.dll"),
                os.path.join("bin2", "mml2vgmIDEx64", "lib", "RealChipCtlWrap64.dll"),
                os.path.join("bin1", "NET6", "RealChipCtlWrap64.dll"),
                "RealChipCtlWrap64.dll"):
        cand = resource_path(rel)
        if not os.path.isfile(cand) or same_path(cand, dest):
            continue
        if _chip_wrap_is_debug(cand):
            continue
        try:
            if not os.path.isfile(dest + ".debug.bak"):
                shutil.copy2(dest, dest + ".debug.bak")
            shutil.copy2(cand, dest)
        except OSError as e:
            log(f"[MML] replace debug chip wrap: {e}", 30)
            return False
        log(f"[MML] replaced the debug RealChipCtlWrap64.dll with {cand}", 20)
        return True
    return False


def _ensure_player_native_deps(player_dir):
    """Put lib\\*.dll next to the player exe.

    PMDDotNETPlayer is .NET Core. RealChipCtlWrap64.dll sits next to the exe but
    P/Invokes c86ctl.dll, which ships in lib\\. .NET Core resolves native
    libraries from the app folder (and deps.json probe paths), not from PATH or a
    lib\\ subfolder, so the player dies with "The specified module could not be
    found" (0x8007007E). Copying the lib DLLs beside the exe is what makes
    -D=WAVE work, and it is harmless for the compilers.
    """
    lib = os.path.join(player_dir, "lib")
    if not os.path.isdir(lib):
        return []
    copied = []
    try:
        names = os.listdir(lib)
    except OSError:
        return []
    for name in names:
        if not name.lower().endswith(".dll"):
            continue
        dest = os.path.join(player_dir, name)
        if os.path.isfile(dest):
            continue
        try:
            shutil.copy2(os.path.join(lib, name), dest)
            copied.append(name)
        except OSError as e:
            log(f"[MML] copy {name}: {e}", 30)
    if copied:
        log(f"[MML] placed {len(copied)} native DLL(s) next to the player: "
            f"{' '.join(copied)}", 20)
    return copied


_PMD_SIDECAR_EXT = {
    ".ppc", ".pvi", ".p86", ".pps", ".ppz", ".pzi", ".pcm", ".pdx", ".bin", ".dat", ".wav",
}
_PMD_LOCK = threading.Lock()


def _copy_sidecars(src_dir, dest_dir, skip_names=()):
    if not src_dir or not os.path.isdir(src_dir):
        return
    skip = {str(n).lower() for n in skip_names}
    try:
        names = os.listdir(src_dir)
    except OSError:
        return
    for name in names:
        if name.lower() in skip:
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext not in _PMD_SIDECAR_EXT:
            continue
        src = os.path.join(src_dir, name)
        dst = os.path.join(dest_dir, name)
        if not os.path.isfile(src) or os.path.isfile(dst):
            continue
        try:
            if os.path.getsize(src) > 80 * 1024 * 1024:
                continue
        except OSError:
            continue
        try:
            shutil.copy2(src, dst)
        except Exception:
            pass


def _wav_stamp(folder):
    found = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return found
    for name in names:
        if os.path.splitext(name)[1].lower() != ".wav":
            continue
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        found[os.path.normcase(os.path.abspath(path))] = (path, st.st_size, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
    return found


def _changed_wavs(folder, before):
    now = _wav_stamp(folder)
    changed = []
    for key, (path, size, mtime) in now.items():
        old = before.get(key)
        if old is None or old[1] != size or old[2] != mtime:
            if size > 128:
                changed.append(path)
    return changed


def _temp_wav():
    fd, tmp = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    return tmp


def _temp_wav_path():
    """Path that does not exist yet (some CLIs refuse to overwrite)."""
    tmp = _temp_wav()
    try:
        os.remove(tmp)
    except Exception:
        pass
    return tmp


def _file_uri(path: str) -> str:
    p = os.path.abspath(path).replace("\\", "/")
    if len(p) >= 2 and p[1] == ":":
        return "file:///" + p
    return "file://" + p


class BaseConverter:
    name = "base"

    @classmethod
    def available(cls) -> bool:
        return False

    @classmethod
    def convert(cls, filepath: str) -> str | None:
        raise NotImplementedError


class FurnaceConverter(BaseConverter):
    name = "furnace"

    @classmethod
    def _exe(cls):
        p = resource_path("furnace.exe")
        if os.path.isfile(p):
            return p
        p = resource_path("furnace")
        if os.path.isfile(p):
            return p
        return None

    @classmethod
    def available(cls) -> bool:
        return cls._exe() is not None

    @classmethod
    def convert(cls, filepath: str) -> str | None:
        exe = cls._exe()
        if not exe:
            log("[Furnace] exe missing", 40)
            return None
        tmp = _temp_wav()
        cmd = [exe, "-noreport", "-output", tmp, filepath]
        if _run(cmd) and os.path.isfile(tmp) and os.path.getsize(tmp) > 128:
            log(f"[Furnace] ok: {filepath}", 20)
            return tmp
        try:
            os.remove(tmp)
        except Exception:
            pass
        log("[Furnace] conversion failed", 40)
        return None


class AsapConverter(BaseConverter):
    name = "asap"

    @classmethod
    def _exe(cls):
        p = resource_path("asapconv.exe")
        if os.path.isfile(p):
            return p
        p = resource_path("asapconv")
        if os.path.isfile(p):
            return p
        return None

    @classmethod
    def available(cls) -> bool:
        return cls._exe() is not None

    @classmethod
    def convert(cls, filepath: str) -> str | None:
        exe = cls._exe()
        if not exe:
            log("[ASAP] exe missing", 40)
            return None
        tmp = _temp_wav()
        if _run([exe, "-o", tmp, filepath]) and os.path.isfile(tmp) and os.path.getsize(tmp) > 128:
            return tmp
        try:
            os.remove(tmp)
        except Exception:
            pass
        log("[ASAP] conversion failed", 40)
        return None


class ZxtuneConverter(BaseConverter):
    name = "zxtune"

    @classmethod
    def _exe(cls):
        for name in ("zxtune-cli.exe", "zxtune123.exe", "zxtune-cli", "zxtune123"):
            p = resource_path(name)
            if os.path.isfile(p):
                return p
        return None

    @classmethod
    def available(cls) -> bool:
        return cls._exe() is not None

    @classmethod
    def convert(cls, filepath: str) -> str | None:
        exe = cls._exe()
        if not exe:
            log("[ZXTune] exe missing", 40)
            return None
        tmp = _temp_wav_path()
        work = tempfile.mkdtemp(prefix="zx_")
        try:
            ext = os.path.splitext(filepath)[1].lower() or ".bin"
            src = os.path.join(work, "in" + ext)
            shutil.copy2(filepath, src)
            out = os.path.join(work, "out.wav")
            cmds = [
                [exe, "--wav", f"filename={out},loops=1", src],
                [exe, "--wav", f"filename={out}", src],
                [exe, "--null", "--wav", f"filename={out}", src],
            ]
            for cmd in cmds:
                try:
                    if os.path.isfile(out):
                        os.remove(out)
                except Exception:
                    pass
                if _run(cmd) and os.path.isfile(out) and os.path.getsize(out) > 128:
                    log(f"[ZXTune] ok args={cmd[1:]}", 20)
                    return _take_wav(out)
        finally:
            shutil.rmtree(work, ignore_errors=True)
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except Exception:
                pass
        log("[ZXTune] conversion failed", 40)
        return None


def _find_tool(names):
    folders = (
        "",
        "mml",
        os.path.join("mml", "compiler"),
        os.path.join("mml", "player"),
        os.path.join("mml", "NET6"),
        os.path.join("bin1", "NET6"),
        os.path.join("bin1", "NetCoreApp31"),
        os.path.join("bin2", "mml2vgmx64"),
        os.path.join("bin2", "mml2vgmIDEx64"),
        "compiler",
        "player",
        "NET6",
        "mml2vgm",
        "mml2vgmx64",
    )
    for name in names:
        for folder in folders:
            rel = os.path.join(folder, name) if folder else name
            p = resource_path(rel)
            if os.path.isfile(p):
                return p
    return None


def _snapshot(folder, exts):
    found = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return found
    for name in names:
        if os.path.splitext(name)[1].lower() not in exts:
            continue
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            found[os.path.normcase(os.path.abspath(path))] = path
    return found


def _fresh(folder, exts, before):
    now = _snapshot(folder, exts)
    return [path for key, path in now.items() if key not in before]


def _take_wav(src):
    tmp = _temp_wav()
    try:
        os.remove(tmp)
    except Exception:
        pass
    shutil.move(src, tmp)
    if os.path.isfile(tmp) and os.path.getsize(tmp) > 128:
        return tmp
    return None


def _copy_sibling_wav(filepath):
    """Use <song>.wav sitting beside the source. Copy, never move the user's file."""
    src = os.path.splitext(filepath)[0] + ".wav"
    if not os.path.isfile(src):
        return None
    try:
        if os.path.getsize(src) <= 128:
            return None
    except OSError:
        return None
    tmp = _temp_wav()
    try:
        shutil.copy2(src, tmp)
    except OSError as e:
        log(f"[MML] cannot copy {os.path.basename(src)}: {e}", 40)
        try:
            os.remove(tmp)
        except OSError:
            pass
        return None
    log(f"[MML] playing the pre-rendered {os.path.basename(src)}", 20)
    return tmp


class PmdConverter(BaseConverter):
    """PC-98 / PC-88 MML. PMD .mml/.M/.M2, or MUCOM .mml/.mub, rendered to WAV."""

    name = "pmd"

    @classmethod
    def _pmd_compiler(cls):
        return _find_tool(("PMDDotNETConsole.exe",))

    @classmethod
    def _pmd_player(cls):
        return _find_tool(("PMDDotNETPlayer.exe",))

    @classmethod
    def _mucom_compiler(cls):
        return _find_tool(("mucomDotNETConsole.exe",))

    @classmethod
    def _mucom_wav(cls):
        return _find_tool(("mucomDotNET2wav.exe",))

    @classmethod
    def _mvc(cls):
        return _find_tool(("mvcx64.exe", "mvc.exe", "mml2vgmx64.exe", "mml2vgm.exe"))

    @classmethod
    def _mdx_compiler(cls):
        return _find_tool(("mml2mdx.exe",))

    @classmethod
    def _pmd2wav(cls):
        return _find_tool(("pmd2wav.exe",))

    @classmethod
    def _render_with_helper(cls, src, folder, timeout=900):
        """Render with pmd2wav.exe (bundled next to the player).

        PMDDotNETPlayer's -D=WAVE mode never drives the driver in the shipped
        build — device 3 creates no output and no render thread — so it can only
        hang waiting for a console key or fail with "演奏失敗". pmd2wav is the
        same EMU path as the player, with the samples written to a WAV instead of
        DirectSound.
        """
        exe = cls._pmd2wav()
        if not exe:
            return None
        ext = os.path.splitext(src)[1].lower()
        board = "86" if ext in (".m2", ".mz") else "AUTO"
        work = tempfile.mkdtemp(prefix="pmd2wav_")
        out = os.path.join(work, "out.wav")
        try:
            ok = _run([exe, f"-B={board}", "-L=1", os.path.abspath(src), out],
                      cwd=folder, timeout=timeout)
            if ok and os.path.isfile(out) and os.path.getsize(out) > 128:
                wav = _take_wav(out)
                if wav:
                    log(f"[MML] pmd2wav rendered {os.path.basename(src)}", 20)
                return wav
            if not ok:
                log(f"[MML] pmd2wav failed on {os.path.basename(src)}", 30)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return None

    @classmethod
    def available(cls) -> bool:
        if cls._pmd2wav():
            return True
        if cls._pmd_compiler() and cls._pmd_player():
            return True
        if cls._mucom_wav() and cls._mucom_compiler():
            return True
        if cls._mvc() and ZxtuneConverter.available():
            return True
        if cls._mdx_compiler() and ZxtuneConverter.available():
            return True
        return False

    @classmethod
    def convert(cls, filepath: str) -> str | None:
        wav = cls._convert(filepath)
        if wav:
            return wav
        # The PMD tools are fussy (debug CRT, console, PCM sidecars). If a WAV was
        # rendered beside the source at some point, that is still this song.
        return _copy_sibling_wav(filepath)

    @classmethod
    def _convert(cls, filepath: str) -> str | None:
        ext = os.path.splitext(filepath)[1].lower()
        folder = os.path.dirname(os.path.abspath(filepath)) or "."
        if ext in (".m", ".m2", ".mz"):
            return cls._pmd_wave(filepath, folder)
        if ext == ".mub":
            return cls._mucom_wave(filepath, folder)
        if ext == ".gwi":
            return cls._mml2vgm(filepath, folder)
        if ext == ".muc":
            compiled = cls._mucom_compile(filepath, folder)
            if compiled:
                return cls._mucom_wave(compiled, os.path.dirname(compiled) or folder)
            return None
        if ext != ".mml":
            return None
        order = _dialect_order(filepath)
        log(f"[MML] dialects {' '.join(order)}", 20)
        junk = {".m", ".m2", ".mz", ".mub", ".vgm", ".vgz", ".mdx", ".wav", ".xgm", ".zgm"}
        for i, name in enumerate(order):
            before = _snapshot(folder, junk)
            timeout = 600 if i == 0 else 180
            wav = cls._try_dialect(name, filepath, folder, timeout)
            if wav:
                log(f"[MML] played as {name}", 20)
                return wav
            for extra in _fresh(folder, junk, before):
                try:
                    os.remove(extra)
                except Exception:
                    pass
        log("[MML] no dialect produced wav", 40)
        return None

    @classmethod
    def _try_dialect(cls, name, filepath, folder, timeout):
        if name == "pmd" and cls._pmd_compiler() and cls._pmd_player():
            compiled = cls._pmd_compile(filepath, folder)
            if compiled and os.path.getsize(compiled) > 32:
                return cls._pmd_wave(compiled, os.path.dirname(compiled) or folder, timeout)
        elif name == "mucom" and cls._mucom_compiler() and cls._mucom_wav():
            compiled = cls._mucom_compile(filepath, folder)
            if compiled and os.path.getsize(compiled) > 32:
                return cls._mucom_wave(compiled, os.path.dirname(compiled) or folder, timeout)
        elif name == "mml2vgm" and cls._mvc() and ZxtuneConverter.available():
            return cls._mml2vgm(filepath, folder)
        elif name == "mdx" and cls._mdx_compiler() and ZxtuneConverter.available():
            return cls._mdx(filepath, folder)
        return None

    @classmethod
    def _pmd_compile(cls, filepath, folder):
        exe = cls._pmd_compiler()
        if not exe:
            log("[MML] PMDDotNETConsole.exe missing", 40)
            return None
        before = _snapshot(folder, {".m", ".m2", ".mz"})
        _run([exe, filepath], cwd=folder, timeout=120, env=_tool_env(exe, chip=False))
        made = _fresh(folder, {".m", ".m2", ".mz"}, before)
        if not made:
            for ext in (".M", ".m", ".M2", ".m2", ".MZ", ".mz"):
                guess = os.path.splitext(filepath)[0] + ext
                if os.path.isfile(guess):
                    made = [guess]
                    break
        if not made:
            log("[MML] PMD compile wrote no .M", 40)
            return None
        made.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        log(f"[MML] compiled {made[0]}", 20)
        return made[0]

    @classmethod
    def _pmd_wave(cls, compiled, folder, timeout=600):
        exe = cls._pmd_player()
        if not exe:
            log("[MML] PMDDotNETPlayer.exe missing", 40)
            return None
        ext = os.path.splitext(compiled)[1].lower()
        board = "-B=86" if ext in (".m2", ".mz") else "-B=AUTO"
        wav = cls._render_with_helper(compiled, folder, timeout)
        if wav:
            return wav
        # No helper (or it failed): try PMDDotNETPlayer -D=WAVE anyway.
        # Render in a private folder. The music folder often already has
        # Th07_01.wav next to Th07_01.M2; rendering there makes the second
        # play look like "no new wav" after the player crashes.
        work = tempfile.mkdtemp(prefix="pmdwork_")
        dest_name = os.path.splitext(os.path.basename(compiled))[0] + ".m"
        dest = os.path.join(work, dest_name)
        try:
            shutil.copy2(compiled, dest)
            skip = {dest_name, os.path.splitext(dest_name)[0] + ".wav", os.path.basename(compiled)}
            _copy_sidecars(folder, work, skip)
            _copy_sidecars(os.path.dirname(os.path.abspath(exe)), work, skip)
        except Exception as e:
            log(f"[MML] prepare {ext} failed: {e}", 40)
            shutil.rmtree(work, ignore_errors=True)
            return None
        before = _wav_stamp(work)
        cmd = [exe, "-D=WAVE", "-L=2", board, dest]
        log(f"[MML] {' '.join(os.path.basename(a) if i == 0 else a for i, a in enumerate(cmd))}", 20)
        player = os.path.dirname(os.path.abspath(exe))
        # One attempt, with the real-chip DLLs left in place and their native
        # dependencies beside the exe. Parking them (the old first attempt) only
        # produced FileNotFoundException, because Program.Main references the
        # assembly on its first line.
        with _PMD_LOCK:
            _restore_parked_dlls(player)
            _use_release_chip_wrap(player)
            _ensure_player_native_deps(player)
            before_player = _wav_stamp(player)
            _run(cmd, cwd=work, timeout=timeout, env=_tool_env(exe, chip=True))
            made = _changed_wavs(work, before) + _changed_wavs(player, before_player)
            if not made:
                log("[MML] PMDDotNETPlayer produced no wav. Known causes: a debug "
                    "RealChipCtlWrap64.dll (needs the Visual Studio debug CRT), "
                    "missing c86ctl.dll beside it, or the player waiting for a "
                    "console key it can never get from a GUI app.", 40)
        wav = None
        try:
            if made:
                want = os.path.splitext(dest)[0] + ".wav"
                made.sort(key=lambda p: (os.path.normcase(p) != os.path.normcase(want), -os.path.getmtime(p)))
                wav = _take_wav(made[0])
                if wav:
                    log(f"[MML] PMD wav {compiled}", 20)
            else:
                log(f"[MML] PMD wrote no wav for {ext}. Player crashed (RealChipCtlWrap) or PCM is not next to the song.", 40)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return wav

    @classmethod
    def _mucom_compile(cls, filepath, folder):
        exe = cls._mucom_compiler()
        if not exe:
            return None
        before = _snapshot(folder, {".mub"})
        if not _run([exe, filepath], cwd=folder, timeout=120):
            log("[MML] mucom compile failed", 30)
            return None
        made = _fresh(folder, {".mub"}, before)
        if not made:
            guess = os.path.splitext(filepath)[0] + ".mub"
            if os.path.isfile(guess):
                return guess
            log("[MML] mucom compile wrote no .mub", 30)
            return None
        made.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return made[0]

    @classmethod
    def _mucom_wave(cls, compiled, folder, timeout=600):
        exe = cls._mucom_wav()
        if not exe:
            log("[MML] mucomDotNET2wav.exe missing", 40)
            return None
        before = _snapshot(folder, {".wav"})
        _run([exe, "-L=2", compiled], cwd=folder, timeout=timeout)
        made = _fresh(folder, {".wav"}, before)
        if not made:
            log("[MML] mucom wrote no wav", 40)
            return None
        made.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        wav = _take_wav(made[0])
        if wav:
            log(f"[MML] mucom wav {compiled}", 20)
        return wav


def _mml_text(path):
    try:
        raw = open(path, "rb").read(80000)
    except OSError:
        return ""
    for enc in ("utf-8-sig", "utf-8", "cp932", "shift_jis"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("latin-1", "replace")


def _dialect_order(path):
    """Score the text, then still try every dialect afterwards."""
    text = _mml_text(path).lower()
    scored = {}

    def bump(name, n):
        scored[name] = scored.get(name, 0) + n

    if "#driver" in text and "mucom" in text:
        bump("mucom", 80)
    if "#voice" in text or ("#pcm" in text and "#pcmfile" not in text):
        bump("mucom", 40)
    if any(s in text for s in (
        "#ppcfile", "#ppsfile", "#p86file", "#fffile", "#option", "#detune", "#filename",
    )):
        bump("pmd", 70)
    if text.startswith("%") or "\n%" in text:
        bump("pmd", 25)
    if any(s in text for s in ("#pcmfile", "#octave-rev", "#ex-pcm")):
        bump("mdx", 60)
    if any(s in text for s in (
        "ym2608", "ym2612", "ym2203", "ym2151", "sn76489", "huc6280", "#clock",
    )):
        bump("mml2vgm", 55)
    order = [name for name, _score in sorted(scored.items(), key=lambda kv: -kv[1])]
    for name in ("pmd", "mucom", "mml2vgm", "mdx"):
        if name not in order:
            order.append(name)
    return order


class _MmlMore(PmdConverter):
    @classmethod
    def _mml2vgm(cls, filepath, folder):
        exe = cls._mvc()
        if not exe:
            return None
        dest = os.path.join(folder, os.path.splitext(os.path.basename(filepath))[0] + ".__dem.vgm")
        before = _snapshot(folder, {".vgm", ".vgz", ".wav"})
        _run([exe, "-v+", filepath, dest], cwd=folder, timeout=120)
        made = _fresh(folder, {".vgm", ".vgz", ".wav"}, before)
        if os.path.isfile(dest) and dest not in made:
            made.append(dest)
        made.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        for src in made:
            low = src.lower()
            if low.endswith(".wav") and os.path.getsize(src) > 128:
                log(f"[MML] mml2vgm wav {src}", 20)
                return _take_wav(src)
            if low.endswith((".vgm", ".vgz")) and os.path.getsize(src) > 32:
                wav = ZxtuneConverter.convert(src)
                if wav:
                    log(f"[MML] mml2vgm via vgm {src}", 20)
                    return wav
        log("[MML] mml2vgm wrote no vgm", 30)
        return None

    @classmethod
    def _mdx(cls, filepath, folder):
        exe = cls._mdx_compiler()
        if not exe:
            return None
        before = _snapshot(folder, {".mdx", ".wav"})
        _run([exe, filepath], cwd=folder, timeout=120)
        made = _fresh(folder, {".mdx", ".wav"}, before)
        guess = os.path.splitext(filepath)[0] + ".mdx"
        if os.path.isfile(guess) and guess not in made:
            made.append(guess)
        for src in made:
            if src.lower().endswith(".wav") and os.path.getsize(src) > 128:
                return _take_wav(src)
            if src.lower().endswith(".mdx") and os.path.getsize(src) > 32:
                wav = ZxtuneConverter.convert(src)
                if wav:
                    log(f"[MML] mdx via zxtune {src}", 20)
                    return wav
        log("[MML] mml2mdx wrote nothing playable", 30)
        return None


PmdConverter._mml2vgm = _MmlMore._mml2vgm
PmdConverter._mdx = _MmlMore._mdx
PmdConverter._mvc = _MmlMore._mvc
PmdConverter._mdx_compiler = _MmlMore._mdx_compiler


class _RenderConverter(BaseConverter):
    """Render a tracker module / MIDI to WAV with the audio.py helpers.

    audio.AudioEngine does the same render, but it is called from the GUI
    thread, so a three minute module froze the window for seconds. These
    classes only borrow the render helpers; they never open a playback device.
    """

    kind = ""

    @classmethod
    def _render(cls, filepath):
        from audio import FluidSynthBackend, OpenMptBackend
        backend = OpenMptBackend() if cls.kind == "openmpt" else FluidSynthBackend()
        try:
            if cls.kind == "openmpt":
                wav = backend._render(filepath)
            else:
                wav = backend._render_midi(filepath)
        except Exception as e:
            log(f"[{cls.kind}] render: {e}", 40)
            wav = None
        finally:
            # _render_midi writes a temp .mid for RMI; nothing else owns it here.
            mid = getattr(backend, "_mid_tmp", None)
            if mid and (not wav or not same_path(mid, wav)):
                try:
                    os.remove(mid)
                except OSError:
                    pass
        if wav:
            log(f"[{cls.kind}] rendered {filepath}", 20)
        return wav

    @classmethod
    def convert(cls, filepath):
        return cls._render(filepath)


class OpenMptConverter(_RenderConverter):
    name = "openmpt"
    kind = "openmpt"

    @classmethod
    def available(cls) -> bool:
        from audio import probe_openmpt
        return bool(probe_openmpt())


class FluidSynthConverter(_RenderConverter):
    name = "fluidsynth"
    kind = "fluidsynth"

    @classmethod
    def available(cls) -> bool:
        from audio import probe_soundfont
        return bool(probe_soundfont())


ENGINE_MAP = {
    "chiptune_cli": FurnaceConverter,
    "furnace": FurnaceConverter,
    "asap": AsapConverter,
    "zxtune": ZxtuneConverter,
    "pmd": PmdConverter,
    "openmpt": OpenMptConverter,
    "fluidsynth": FluidSynthConverter,
}


class FfmpegDecodeThread(QThread):
    """Local M4A/AAC/WMA/… → WAV off the UI thread. Interruption kills ffmpeg."""
    decoded = Signal(str)

    def __init__(self, filepath):
        super().__init__()
        self.filepath = filepath

    def run(self):
        from audio import _ffmpeg_decode_to_wav
        wav = ""
        if not (hasattr(self, "isInterruptionRequested") and self.isInterruptionRequested()):
            wav = _ffmpeg_decode_to_wav(self.filepath, cancel=self.isInterruptionRequested) or ""
        if not (hasattr(self, "isInterruptionRequested") and self.isInterruptionRequested()):
            self.decoded.emit(wav)


class DurationScanThread(QThread):
    """F10: read durations off the UI thread. One signal per file.

    Uses dem_tools.exe (Rust, all cores) when it is there; the Python loop is
    the fallback. Both emit the same progress signals.
    """
    progress = Signal(int, int, str, int)
    done = Signal(int, int)

    def __init__(self, paths):
        super().__init__()
        self.paths = list(paths)

    def _cancel(self):
        if hasattr(self, "isInterruptionRequested"):
            return self.isInterruptionRequested()
        return False

    def run(self):
        from core import probe_file_duration_ms
        import rusttools

        total = len(self.paths)
        if rusttools.available():
            state = {"done": 0, "ok": 0}

            def on_result(item):
                state["done"] += 1
                if item.get("ok"):
                    state["ok"] += 1
                self.progress.emit(
                    state["done"], total, item.get("path", ""),
                    int(item.get("duration_ms") or -1))

            result = rusttools.probe_many(
                self.paths, on_result=on_result, cancel=self._cancel)
            if result is not None:
                self.done.emit(state["ok"], total)
                return
            # helper died: fall through to the Python loop

        ok = 0
        for i, path in enumerate(self.paths, 1):
            if self._cancel():
                self.done.emit(ok, total)
                return
            ms = 0
            try:
                ms = int(probe_file_duration_ms(path) or 0)
            except Exception:
                ms = 0
            if ms > 0:
                ok += 1
            self.progress.emit(i, total, path, ms)
        self.done.emit(ok, total)


class ConversionThread(QThread):
    finished = Signal(str)

    def __init__(self, engine_type, filepath):
        super().__init__()
        self.engine_type = engine_type
        self.filepath = filepath

    def run(self):
        if hasattr(self, "isInterruptionRequested") and self.isInterruptionRequested():
            return
        _tls.cancel = self.isInterruptionRequested
        cls = ENGINE_MAP.get(self.engine_type)
        try:
            result = cls.convert(self.filepath) if cls else None
        finally:
            _tls.cancel = None
        if not (hasattr(self, "isInterruptionRequested") and self.isInterruptionRequested()):
            self.finished.emit(result or "")

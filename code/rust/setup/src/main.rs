// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 999jjkl
// dem_player_setup — per-user installer for dem_player.
//
// Why a separate installer instead of "unzip somewhere": the player keeps its
// data (settings, playlists, history, cache) in a `data\` folder next to the
// exe. Under C:\Program Files that folder is read-only, so a per-user install
// into %LOCALAPPDATA%\dem_player is the only place where the app works without
// admin rights and without breaking its own storage.
//
// Everything is resolved from std::env::current_exe() and the known folders —
// no path from the build machine is ever baked in. All paths written to the
// registry are absolute on purpose (Windows expects that), but they are computed
// at install time, so moving the machine/user still works.
//
// Usage:
//   dem_player_setup.exe                     install for this user
//   dem_player_setup.exe --dir D:\Games\dem  install elsewhere
//   dem_player_setup.exe --portable D:\Apps  just extract, no shortcut/registry
//   dem_player_setup.exe --uninstall         remove the per-user install
//   dem_player_setup.exe --dry-run           print what would happen
//
// The payload is `payload.zip` next to the exe (or --payload <file>).

use std::ffi::OsStr;
use std::fs::{self, File};
use std::io::{self, BufReader};
use std::path::{Path, PathBuf};
use std::process::Command;

const APP_NAME: &str = "dem_player";
const EXE_NAME: &str = "dem_player.exe";
const VERSION: &str = match option_env!("DEM_VERSION") {
    Some(v) => v,
    None => "0.0.0",
};
const UNINSTALL_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\dem_player";

#[derive(Default)]
struct Options {
    dir: Option<PathBuf>,
    payload: Option<PathBuf>,
    portable: bool,
    uninstall: bool,
    no_shortcuts: bool,
    no_registry: bool,
    dry_run: bool,
    purge: bool,
    quiet: bool,
    yes: bool,
}

fn main() {
    let opts = match parse_args() {
        Ok(o) => o,
        Err(e) => {
            eprintln!("dem_player_setup: {e}");
            std::process::exit(2);
        }
    };

    let target = match opts.dir.clone() {
        Some(d) => d,
        None => {
            // Ask where to install unless this is scripted or an uninstall.
            if opts.uninstall || opts.yes || opts.dry_run || opts.quiet {
                default_dir()
            } else {
                match ask_dir(&default_dir()) {
                    Some(d) => d,
                    None => {
                        if !opts.quiet {
                            println!("cancelled");
                        }
                        return;
                    }
                }
            }
        }
    };

    let result = if opts.uninstall {
        uninstall(&target, &opts)
    } else {
        install(&target, &opts)
    };

    match result {
        Ok(()) => {}
        Err(e) => {
            eprintln!("dem_player_setup: {e}");
            if !opts.quiet {
                pause();
            }
            std::process::exit(1);
        }
    }
    if !opts.quiet && !opts.dry_run {
        pause();
    }
}

fn parse_args() -> Result<Options, String> {
    let mut o = Options::default();
    let mut args = std::env::args().skip(1);
    while let Some(a) = args.next() {
        match a.as_str() {
            "--dir" => {
                o.dir = Some(PathBuf::from(
                    args.next().ok_or("--dir needs a path")?,
                ))
            }
            "--payload" => {
                o.payload = Some(PathBuf::from(
                    args.next().ok_or("--payload needs a file")?,
                ))
            }
            "--portable" => o.portable = true,
            "--uninstall" => o.uninstall = true,
            "--no-shortcuts" => o.no_shortcuts = true,
            "--no-registry" => o.no_registry = true,
            "--dry-run" => o.dry_run = true,
            "--purge" => o.purge = true,
            "--quiet" | "-q" => o.quiet = true,
            "--yes" | "-y" => o.yes = true,
            "-h" | "--help" | "/?" => {
                print_help();
                std::process::exit(0);
            }
            other => return Err(format!("unknown option {other}")),
        }
    }
    if o.portable {
        o.no_shortcuts = true;
        o.no_registry = true;
    }
    Ok(o)
}

fn print_help() {
    println!(
        "dem_player_setup {VERSION}\n\n  \
         --dir <path>        install folder (asks when omitted)\n  \
         --payload <file>    payload zip (default: payload.zip next to this exe)\n  \
         --portable          extract only, no shortcuts and no registry\n  \
         --uninstall         remove the install\n  \
         --purge             with --uninstall: also delete the data\\ folder\n  \
         --no-shortcuts      skip Start Menu / Desktop shortcuts\n  \
         --no-registry       skip the Add/Remove Programs entry\n  \
         --yes               do not ask for the folder, use the default\n  \
         --dry-run           print the actions without doing them"
    );
}

fn default_dir() -> PathBuf {
    dirs::data_local_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join(APP_NAME)
}

/// Ask for the install folder: GUI picker first, console prompt if that is not
/// available. Returns None when the user cancels.
fn ask_dir(default: &Path) -> Option<PathBuf> {
    match pick_folder(default) {
        Picked::Dir(path) => return Some(path),
        Picked::Cancelled => return None,
        Picked::Unavailable => {}
    }
    use std::io::Write;
    print!(
        "Install folder [{}] (Enter = default, or type a path): ",
        default.display()
    );
    let _ = io::stdout().flush();
    let mut line = String::new();
    if io::stdin().read_line(&mut line).is_err() {
        return None;
    }
    let text = line.trim().trim_matches('"');
    if text.is_empty() {
        return Some(default.to_path_buf());
    }
    if text.eq_ignore_ascii_case("n") || text.eq_ignore_ascii_case("no") {
        return None;
    }
    Some(PathBuf::from(text))
}

enum Picked {
    Dir(PathBuf),
    Cancelled,
    Unavailable,
}

fn pick_folder(default: &Path) -> Picked {
    let script = format!(
        "Add-Type -AssemblyName System.Windows.Forms | Out-Null; \
         $d = New-Object System.Windows.Forms.FolderBrowserDialog; \
         $d.Description = 'Choose the dem_player install folder'; \
         $d.SelectedPath = '{}'; \
         $d.ShowNewFolderButton = $true; \
         if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {{ Write-Output $d.SelectedPath }}",
        ps_escape(default)
    );
    let output = Command::new("powershell")
        .args([
            "-NoProfile",
            "-STA",
            "-WindowStyle",
            "Hidden",
            "-Command",
            &script,
        ])
        .output();
    match output {
        Ok(out) if out.status.success() => {
            let path = String::from_utf8_lossy(&out.stdout).trim().to_string();
            if path.is_empty() {
                Picked::Cancelled
            } else {
                Picked::Dir(PathBuf::from(path))
            }
        }
        _ => Picked::Unavailable,
    }
}

fn payload_path(opts: &Options) -> PathBuf {
    if let Some(p) = &opts.payload {
        return p.clone();
    }
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."));
    exe_dir.join("payload.zip")
}

fn install(target: &Path, opts: &Options) -> Result<(), String> {
    let payload = payload_path(opts);
    if !payload.is_file() {
        return Err(format!(
            "payload not found: {}\n  put payload.zip next to the setup exe, or use --payload",
            payload.display()
        ));
    }

    say(opts, &format!("dem_player {VERSION}"));
    say(opts, &format!("  payload : {}", payload.display()));
    say(opts, &format!("  install : {}", target.display()));

    if opts.dry_run {
        say(opts, "  (dry run: nothing is written)");
        return Ok(());
    }

    if target
        .to_string_lossy()
        .to_lowercase()
        .contains("program files")
    {
        say(
            opts,
            "  warning: Program Files is read-only for data\\; pick another folder",
        );
    }

    // An older install (or a portable copy) already has playlists in data\.
    // Never overwrite those with the payload's empty folder.
    let existing = target.join(EXE_NAME).is_file() || target.join("data").is_dir();
    if existing {
        say(opts, "  existing install found: keeping its data\\ folder");
    }

    fs::create_dir_all(target).map_err(|e| format!("create {}: {e}", target.display()))?;

    let count = extract(&payload, target, existing)?;
    say(opts, &format!("  extracted {count} files"));

    // Keep an uninstaller inside the install folder so the Add/Remove entry
    // keeps working even if the original setup exe is deleted.
    if let Ok(me) = std::env::current_exe() {
        let uninstaller = target.join("uninstall.exe");
        if !same_file(&me, &uninstaller) {
            if let Err(e) = fs::copy(&me, &uninstaller) {
                say(opts, &format!("  warning: could not copy the uninstaller: {e}"));
            }
        }
    }

    if !opts.no_shortcuts {
        add_shortcuts(target, opts)?;
    }
    if !opts.no_registry {
        write_registry(target, opts)?;
    }

    say(opts, "  done");
    say(
        opts,
        &format!("  run: {}", target.join(EXE_NAME).display()),
    );
    Ok(())
}

fn uninstall(target: &Path, opts: &Options) -> Result<(), String> {
    say(opts, &format!("removing dem_player from {}", target.display()));

    if opts.dry_run {
        say(opts, "  (dry run: nothing is removed)");
        return Ok(());
    }
    if !target.exists() {
        say(opts, "  nothing to remove");
        return Ok(());
    }

    if !opts.no_shortcuts {
        for lnk in shortcut_paths() {
            remove_file(&lnk, opts);
        }
    }
    if !opts.no_registry {
        remove_registry(opts);
    }

    // Stop a running copy first: Windows will not delete a locked exe.
    let exe = target.join(EXE_NAME);
    if exe.is_file() {
        let mut cmd = Command::new("taskkill");
        cmd.args(["/F", "/IM", EXE_NAME]);
        let _ = cmd.output();
        std::thread::sleep(std::time::Duration::from_millis(300));
    }

    let data = target.join("data");
    let keep_data = data.is_dir() && !opts.purge;
    let mut errors = 0;
    match fs::read_dir(target) {
        Ok(entries) => {
            for entry in entries.flatten() {
                let path = entry.path();
                if keep_data && path == data {
                    continue;
                }
                if let Err(e) = remove_path(&path) {
                    errors += 1;
                    say(opts, &format!("  could not remove {}: {e}", path.display()));
                }
            }
        }
        Err(e) => return Err(format!("read {}: {e}", target.display())),
    }

    if keep_data {
        say(
            opts,
            &format!("  kept your data: {}", data.display()),
        );
        say(opts, "  (use --purge to delete it too)");
    }
    if let Ok(mut entries) = fs::read_dir(target) {
        if entries.next().is_none() {
            let _ = fs::remove_dir(target);
        }
    }
    if errors > 0 {
        return Err(format!("{errors} item(s) could not be removed"));
    }
    say(opts, "  done");
    Ok(())
}

fn extract(payload: &Path, target: &Path, keep_data: bool) -> Result<usize, String> {
    let file = File::open(payload).map_err(|e| format!("open payload: {e}"))?;
    let mut archive =
        zip::ZipArchive::new(BufReader::new(file)).map_err(|e| format!("read zip: {e}"))?;

    // Accept both layouts: files at the zip root (what make_payload.ps1 writes)
    // and everything under a single dem_player/ folder (a hand-made zip).
    let names: Vec<String> = (0..archive.len())
        .map(|i| {
            archive
                .by_index(i)
                .ok()
                .and_then(|e| e.name().ok().map(|n| n.to_string()))
                .unwrap_or_default()
        })
        .collect();
    let strip = if !names.is_empty()
        && names
            .iter()
            .all(|n| n == "dem_player/" || n.starts_with("dem_player/"))
    {
        "dem_player/"
    } else {
        ""
    };

    let mut count = 0usize;
    for i in 0..archive.len() {
        let mut entry = archive
            .by_index(i)
            .map_err(|e| format!("zip entry {i}: {e}"))?;

        let entry_name = entry
            .name()
            .map(|n| n.to_string())
            .unwrap_or_default();
        let raw = entry_name.strip_prefix(strip).unwrap_or(&entry_name);
        // Reject absolute paths and "..", so a hostile zip cannot write outside
        // the install folder.
        let rel = match safe_rel(raw) {
            Some(p) if !p.as_os_str().is_empty() => p,
            _ => continue,
        };
        if keep_data && first_component_is(&rel, "data") {
            continue;
        }
        let out = target.join(&rel);

        if entry.is_dir() {
            fs::create_dir_all(&out).map_err(|e| format!("mkdir {}: {e}", out.display()))?;
            continue;
        }
        if let Some(parent) = out.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("mkdir {}: {e}", parent.display()))?;
        }
        let mut dst = File::create(&out).map_err(|e| format!("create {}: {e}", out.display()))?;
        io::copy(&mut entry, &mut dst).map_err(|e| format!("write {}: {e}", out.display()))?;
        count += 1;
    }
    Ok(count)
}

/// Normal components only: no drive letters, no roots, no `..`.
fn safe_rel(name: &str) -> Option<PathBuf> {
    use std::path::Component;
    let path = Path::new(name);
    if path.is_absolute() {
        return None;
    }
    let mut out = PathBuf::new();
    for part in path.components() {
        match part {
            Component::Normal(p) => out.push(p),
            Component::CurDir => {}
            _ => return None,
        }
    }
    Some(out)
}

fn first_component_is(path: &Path, name: &str) -> bool {
    use std::path::Component;
    match path.components().next() {
        Some(Component::Normal(first)) => first.to_string_lossy().eq_ignore_ascii_case(name),
        _ => false,
    }
}

fn shortcut_paths() -> Vec<PathBuf> {
    let mut out = Vec::new();
    if let Some(appdata) = dirs::data_dir() {
        out.push(
            appdata
                .join(r"Microsoft\Windows\Start Menu\Programs")
                .join(format!("{APP_NAME}.lnk")),
        );
    }
    if let Some(desktop) = dirs::desktop_dir() {
        out.push(desktop.join(format!("{APP_NAME}.lnk")));
    }
    out
}

fn add_shortcuts(target: &Path, opts: &Options) -> Result<(), String> {
    let exe = target.join(EXE_NAME);
    for lnk in shortcut_paths() {
        if let Some(parent) = lnk.parent() {
            let _ = fs::create_dir_all(parent);
        }
        // WScript.Shell is the least code that reliably makes a .lnk on Windows.
        let script = format!(
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{}');\
             $s.TargetPath='{}';$s.WorkingDirectory='{}';$s.IconLocation='{},0';$s.Save()",
            ps_escape(&lnk),
            ps_escape(&exe),
            ps_escape(target),
            ps_escape(&exe)
        );
        let status = Command::new("powershell")
            .args(["-NoProfile", "-NonInteractive", "-Command", &script])
            .status();
        match status {
            Ok(s) if s.success() => say(opts, &format!("  shortcut: {}", lnk.display())),
            _ => say(opts, &format!("  warning: shortcut failed: {}", lnk.display())),
        }
    }
    Ok(())
}

fn write_registry(target: &Path, opts: &Options) -> Result<(), String> {
    let installer = target.join("uninstall.exe");
    let icon = target.join(EXE_NAME);
    let result = (|| -> io::Result<()> {
        let hkcu = winreg::RegKey::predef(winreg::enums::HKEY_CURRENT_USER);
        let (key, _) = hkcu.create_subkey(UNINSTALL_KEY)?;
        key.set_value("DisplayName", &APP_NAME.to_string())?;
        key.set_value("DisplayVersion", &VERSION.to_string())?;
        key.set_value("Publisher", &"999jjkl".to_string())?;
        key.set_value("InstallLocation", &target.to_string_lossy().to_string())?;
        key.set_value("DisplayIcon", &icon.to_string_lossy().to_string())?;
        key.set_value(
            "UninstallString",
            &format!("\"{}\" --uninstall --dir \"{}\"",
                installer.to_string_lossy(),
                target.to_string_lossy()),
        )?;
        key.set_value("NoModify", &1u32)?;
        key.set_value("NoRepair", &1u32)?;
        Ok(())
    })();
    match result {
        Ok(()) => {
            say(opts, "  added to Apps & Features");
            Ok(())
        }
        Err(e) => {
            say(opts, &format!("  warning: registry entry failed: {e}"));
            Ok(())
        }
    }
}

fn remove_registry(opts: &Options) {
    let hkcu = winreg::RegKey::predef(winreg::enums::HKEY_CURRENT_USER);
    match hkcu.delete_subkey_all(UNINSTALL_KEY) {
        Ok(()) => say(opts, "  removed the registry entry"),
        Err(_) => {}
    }
}

fn remove_file(path: &Path, opts: &Options) {
    if path.exists() {
        match fs::remove_file(path) {
            Ok(()) => say(opts, &format!("  removed {}", path.display())),
            Err(e) => say(opts, &format!("  could not remove {}: {e}", path.display())),
        }
    }
}

fn remove_path(path: &Path) -> io::Result<()> {
    if path.is_dir() {
        fs::remove_dir_all(path)
    } else {
        fs::remove_file(path)
    }
}

fn same_file(a: &Path, b: &Path) -> bool {
    match (fs::canonicalize(a), fs::canonicalize(b)) {
        (Ok(x), Ok(y)) => x == y,
        _ => false,
    }
}

fn ps_escape(path: &Path) -> String {
    path.to_string_lossy().replace('\'', "''")
}

fn say(opts: &Options, text: &str) {
    if !opts.quiet {
        println!("{text}");
    }
}

fn pause() {
    use std::io::Write;
    print!("\nPress Enter to close...");
    let _ = io::stdout().flush();
    let mut line = String::new();
    let _ = io::stdin().read_line(&mut line);
}

#[allow(dead_code)]
fn os_str(p: &Path) -> &OsStr {
    p.as_os_str()
}

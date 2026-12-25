// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 999jjkl
// dem_tools — the file-intelligence half of dem_player, in Rust.
//
// Everything here is a pure function over paths: no audio device, no UI, no
// state. Python keeps the app shell and calls this executable; if the exe is
// missing, rusttools.py falls back to the Python implementations in core.py.
//
//   dem_tools probe [--stdin] [paths...]      duration of each file (JSON lines)
//   dem_tools scan <dir> [--recursive] [--ext mp3,flac,...]
//   dem_tools cue <file.cue>                  JSON array, same fields as core.parse_cue_file
//   dem_tools m3u <file.m3u>                  JSON array of paths/URLs
//
// Output is one JSON object per line so the caller can stream progress.

mod cue;
mod m3u;
mod probe;
mod scan;

use std::io::{self, BufRead, Write};

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.is_empty() {
        usage();
        std::process::exit(2);
    }

    match args[0].as_str() {
        "probe" => probe_cmd(&args[1..]),
        "scan" => scan_cmd(&args[1..]),
        "cue" => json_array(&cue::parse(&args[1])),
        "m3u" => json_array(&m3u::parse(&args[1])),
        "version" => {
            println!("dem_tools {}", env!("CARGO_PKG_VERSION"));
        }
        "-h" | "--help" | "/?" => usage(),
        other => {
            eprintln!("dem_tools: unknown command {other}");
            usage();
            std::process::exit(2);
        }
    }
}

fn usage() {
    eprintln!(
        "usage:\n  \
         dem_tools probe [--stdin] [paths...]\n  \
         dem_tools scan <dir> [--recursive] [--ext mp3,flac,...]\n  \
         dem_tools cue <file.cue>\n  \
         dem_tools m3u <file.m3u>\n  \
         dem_tools version"
    );
}

fn probe_cmd(args: &[String]) {
    let mut from_stdin = false;
    let mut paths: Vec<String> = Vec::new();
    for a in args {
        if a == "--stdin" {
            from_stdin = true;
        } else if a.starts_with('-') {
            eprintln!("dem_tools: ignoring option {a}");
        } else {
            paths.push(a.clone());
        }
    }
    if from_stdin {
        let stdin = io::stdin();
        for line in stdin.lock().lines() {
            match line {
                Ok(p) if !p.trim().is_empty() => paths.push(p.trim().to_string()),
                Ok(_) => {}
                Err(_) => break,
            }
        }
    }
    if paths.is_empty() {
        return;
    }
    // One process, all cores. Each finished line is flushed so the caller can
    // update its progress as results arrive (order is not preserved). Each
    // worker takes the stdout lock for its line; the lock serialises writes.
    use rayon::prelude::*;
    paths.par_iter().for_each(|p| {
        let r = probe::one(p);
        let line = serde_json::to_string(&r).unwrap_or_else(|_| "{}".to_string());
        let stdout = io::stdout();
        let mut w = stdout.lock();
        let _ = writeln!(w, "{line}");
        let _ = w.flush();
    });
}

fn scan_cmd(args: &[String]) {
    let mut dir = None;
    let mut recursive = false;
    let mut exts: Vec<String> = Vec::new();
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--recursive" | "-r" => recursive = true,
            "--ext" => {
                i += 1;
                if i < args.len() {
                    exts = args[i]
                        .split(',')
                        .map(|s| s.trim().trim_start_matches('.').to_ascii_lowercase())
                        .filter(|s| !s.is_empty())
                        .collect();
                }
            }
            other => dir = Some(other.to_string()),
        }
        i += 1;
    }
    let dir = match dir {
        Some(d) => d,
        None => {
            eprintln!("dem_tools scan: missing directory");
            std::process::exit(2);
        }
    };
    let stdout = io::stdout();
    let mut w = stdout.lock();
    for r in scan::run(&dir, recursive, &exts) {
        if let Ok(line) = serde_json::to_string(&r) {
            let _ = writeln!(w, "{line}");
        }
    }
    let _ = w.flush();
}

fn json_array<T: serde::Serialize>(items: &[T]) {
    match serde_json::to_string(items) {
        Ok(s) => println!("{s}"),
        Err(e) => {
            eprintln!("dem_tools: {e}");
            std::process::exit(1);
        }
    }
}

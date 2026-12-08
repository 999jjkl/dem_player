// Folder scan: walk (optionally recursively), filter by extension, probe in
// parallel. Same JSON shape as `probe`.
//
// The walk is plain std::fs on purpose: walkdir pulls in windows-sys, whose
// GNU import libraries need dlltool, and that would force every builder to
// install MinGW binutils just to compile this.

use crate::probe::ProbeResult;
use rayon::prelude::*;
use std::path::Path;

pub fn run(dir: &str, recursive: bool, exts: &[String]) -> Vec<ProbeResult> {
    let root = Path::new(dir);
    if !root.is_dir() {
        return Vec::new();
    }
    let mut files: Vec<String> = Vec::new();
    collect(root, recursive, exts, &mut files);

    let mut out: Vec<ProbeResult> = files.par_iter().map(|p| crate::probe::one(p)).collect();
    out.sort_by(|a, b| a.path.to_ascii_lowercase().cmp(&b.path.to_ascii_lowercase()));
    out
}

fn collect(dir: &Path, recursive: bool, exts: &[String], out: &mut Vec<String>) {
    let entries = match std::fs::read_dir(dir) {
        Ok(e) => e,
        Err(_) => return,
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let kind = match entry.file_type() {
            Ok(k) => k,
            Err(_) => continue,
        };
        if kind.is_dir() {
            if recursive {
                collect(&path, recursive, exts, out);
            }
        } else if kind.is_file() && ext_matches(&path, exts) {
            out.push(path.to_string_lossy().to_string());
        }
    }
}

fn ext_matches(path: &Path, exts: &[String]) -> bool {
    if exts.is_empty() {
        return true;
    }
    match path.extension() {
        Some(ext) => {
            let ext = ext.to_string_lossy();
            exts.iter()
                .any(|want| want.eq_ignore_ascii_case(ext.as_ref()))
        }
        None => false,
    }
}

// M3U parser. Same result list as core.parse_m3u: stream URLs stay verbatim,
// relative files become absolute against the playlist folder, comments and
// missing files are dropped.
//
// Encoding order matches Python: UTF-16 by BOM, then UTF-8, GBK, Big5, latin-1.

use encoding_rs::{BIG5, GB18030};
use std::path::{Path, PathBuf};

const SCHEMES: [&str; 7] = [
    "http://", "https://", "mms://", "mmsh://", "rtmp://", "rtmps://", "rtsp://",
];

pub fn parse(m3u_path: &str) -> Vec<String> {
    let raw = match std::fs::read(m3u_path) {
        Ok(b) => b,
        Err(_) => return Vec::new(),
    };
    let text = decode(&raw);
    let base = Path::new(m3u_path)
        .parent()
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| PathBuf::from("."));

    let mut items = Vec::new();
    for raw_line in text.lines() {
        let line = raw_line.trim().trim_matches('"').trim_matches('\'').trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let low = line.to_ascii_lowercase();
        if SCHEMES.iter().any(|s| low.starts_with(s)) {
            items.push(line.to_string());
            continue;
        }
        let full = if Path::new(line).is_absolute() {
            PathBuf::from(line)
        } else {
            base.join(line)
        };
        if full.is_file() {
            items.push(full.to_string_lossy().to_string());
        }
    }
    items
}

fn decode(raw: &[u8]) -> String {
    if raw.starts_with(&[0xFF, 0xFE]) {
        return encoding_rs::UTF_16LE
            .decode_without_bom_handling_and_without_replacement(&raw[2..])
            .map(|s| s.into_owned())
            .unwrap_or_default();
    }
    if raw.starts_with(&[0xFE, 0xFF]) {
        return encoding_rs::UTF_16BE
            .decode_without_bom_handling_and_without_replacement(&raw[2..])
            .map(|s| s.into_owned())
            .unwrap_or_default();
    }
    // UTF-8 with or without BOM.
    let body = raw.strip_prefix(&[0xEF, 0xBB, 0xBF]).unwrap_or(raw);
    if let Ok(s) = std::str::from_utf8(body) {
        return s.to_string();
    }
    // Same order as the Python loop: gbk, big5, then latin-1.
    for enc in [GB18030, BIG5] {
        if let Some(s) = enc.decode_without_bom_handling_and_without_replacement(body) {
            return s.into_owned();
        }
    }
    body.iter().map(|&b| b as char).collect()
}

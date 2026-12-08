// CUE sheet parser. Byte-for-byte behaviour of core.parse_cue_file:
// FILE / TRACK / TITLE / PERFORMER / INDEX 01, and end_ms from the next track
// that references the same audio file.

use serde::Serialize;
use std::path::{Path, PathBuf};

#[derive(Serialize)]
pub struct Track {
    pub number: u32,
    #[serde(rename = "type")]
    pub kind: String,
    pub file: Option<String>,
    pub title: String,
    pub performer: String,
    pub index01: i64,
    pub end_ms: Option<i64>,
}

pub fn parse(cue_path: &str) -> Vec<Track> {
    let raw = match std::fs::read(cue_path) {
        Ok(b) => b,
        Err(_) => return Vec::new(),
    };
    // Python reads with utf-8-sig and errors="ignore".
    let text = String::from_utf8_lossy(&raw);
    let text = text.strip_prefix('\u{feff}').unwrap_or(&text);

    let cue_dir = Path::new(cue_path)
        .parent()
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| PathBuf::from("."));

    let mut tracks: Vec<Track> = Vec::new();
    let mut current: Option<Track> = None;
    let mut audio_file: Option<String> = None;

    for raw_line in text.lines() {
        let line = raw_line.trim();
        if line.is_empty() {
            continue;
        }
        let upper = line.to_ascii_uppercase();

        if upper.starts_with("FILE") {
            if let Some((name, _rest)) = split_quoted(line) {
                audio_file = Some(resolve(&cue_dir, &name));
            }
        } else if upper.starts_with("TRACK") {
            if let Some(mut t) = parse_track(line) {
                if let Some(prev) = current.take() {
                    tracks.push(prev);
                }
                t.file = audio_file.clone();
                current = Some(t);
            }
        } else if upper.starts_with("TITLE") {
            if let Some(t) = current.as_mut() {
                t.title = value_after_keyword(line);
            }
        } else if upper.starts_with("PERFORMER") {
            if let Some(t) = current.as_mut() {
                t.performer = value_after_keyword(line);
            }
        } else if upper.starts_with("INDEX") {
            if let Some(t) = current.as_mut() {
                if let Some((idx, ms)) = parse_index(line) {
                    if idx == 1 {
                        t.index01 = ms;
                    }
                }
            }
        }
    }
    if let Some(t) = current.take() {
        tracks.push(t);
    }

    // end_ms: only when the next track is in the same audio file.
    for i in 0..tracks.len() {
        let next = tracks.get(i + 1).map(|t| (t.file.clone(), t.index01));
        tracks[i].end_ms = match next {
            Some((file, start)) if file == tracks[i].file => Some(start),
            _ => None,
        };
    }
    tracks
}

fn resolve(dir: &Path, name: &str) -> String {
    let p = Path::new(name);
    let joined = if p.is_absolute() {
        p.to_path_buf()
    } else {
        dir.join(p)
    };
    joined.to_string_lossy().to_string()
}

/// `FILE "name" WAVE` -> ("name", "WAVE"). Only matches when quoted, like the
/// Python regex.
fn split_quoted(line: &str) -> Option<(String, String)> {
    let rest = line
        .get(0..4)
        .filter(|s| s.eq_ignore_ascii_case("file"))
        .map(|_| line[4..].trim_start())?;
    let first = rest.find('"')?;
    let after = &rest[first + 1..];
    let end = after.find('"')?;
    Some((after[..end].to_string(), after[end + 1..].trim().to_string()))
}

fn parse_track(line: &str) -> Option<Track> {
    let mut it = line.split_whitespace();
    let kw = it.next()?;
    if !kw.eq_ignore_ascii_case("TRACK") {
        return None;
    }
    let number: u32 = it.next()?.parse().ok()?;
    let kind = it.next()?.to_ascii_uppercase();
    Some(Track {
        number,
        kind,
        file: None,
        title: String::new(),
        performer: String::new(),
        index01: 0,
        end_ms: None,
    })
}

/// TITLE "Foo" / TITLE Foo -> Foo
fn value_after_keyword(line: &str) -> String {
    let mut it = line.splitn(2, char::is_whitespace);
    let _kw = it.next();
    let rest = it.next().unwrap_or("").trim();
    rest.trim_matches('"').trim().to_string()
}

/// INDEX 01 mm:ss:ff -> (1, milliseconds). 75 frames per second, like the
/// Python parser.
fn parse_index(line: &str) -> Option<(u32, i64)> {
    let mut it = line.split_whitespace();
    let _kw = it.next()?;
    let idx: u32 = it.next()?.parse().ok()?;
    let stamp = it.next()?;
    let mut parts = stamp.split(':');
    let mm: i64 = parts.next()?.parse().ok()?;
    let ss: i64 = parts.next()?.parse().ok()?;
    let ff: i64 = parts.next()?.parse().ok()?;
    Some((idx, mm * 60_000 + ss * 1000 + (ff * 1000) / 75))
}

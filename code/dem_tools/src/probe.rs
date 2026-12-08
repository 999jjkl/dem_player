// Duration probing. Mirrors core.probe_file_duration_ms: a file we cannot read
// returns -1 / ok=false so the caller can decide whether to fall back.

use lofty::file::AudioFile;
use serde::Serialize;

#[derive(Serialize)]
pub struct ProbeResult {
    pub path: String,
    pub duration_ms: i64,
    pub ok: bool,
    #[serde(skip_serializing_if = "String::is_empty")]
    pub error: String,
}

pub fn one(path: &str) -> ProbeResult {
    match probe_duration_ms(path) {
        Some(ms) if ms > 0 => ProbeResult {
            path: path.to_string(),
            duration_ms: ms as i64,
            ok: true,
            error: String::new(),
        },
        Some(_) => ProbeResult {
            path: path.to_string(),
            duration_ms: -1,
            ok: false,
            error: "zero length".into(),
        },
        None => ProbeResult {
            path: path.to_string(),
            duration_ms: -1,
            ok: false,
            error: "no duration".into(),
        },
    }
}

fn probe_duration_ms(path: &str) -> Option<u64> {
    // lofty reads tags and properties for the formats it knows (mp3, flac,
    // ogg, wav, m4a, aiff, ape, wv ...). Tracker modules, SID, VGM and PMD are
    // not its business: those return None and Python probes them itself.
    let tagged = lofty::read_from_path(path).ok()?;
    let dur = tagged.properties().duration();
    let ms = dur.as_millis() as u64;
    if ms == 0 { None } else { Some(ms) }
}

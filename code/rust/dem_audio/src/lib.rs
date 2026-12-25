// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 999jjkl
// dem_audio — Rust playback engine for dem_player (PyO3 extension module).
//
// Python keeps the UI and the routing between decoders. This module replaces
// the miniaudio backend for local files: decode with symphonia, play with cpal,
// meter in the audio callback, and report state through a small polling API
// instead of callbacks into Python (that was the source of the old
// cross-thread QTimer bug).
//
// v1 scope, on purpose: local files only, one output device, mono/stereo,
// no sample-rate conversion. `play()` returns False for anything else and
// AudioEngine falls back to the Python backends, so a file that used to play
// still plays.

use std::fs::File;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{SampleFormat, SampleRate, StreamConfig};
use pyo3::prelude::*;
use symphonia::core::audio::SampleBuffer;
use symphonia::core::codecs::DecoderOptions;
use symphonia::core::formats::FormatOptions;
use symphonia::core::io::MediaSourceStream;
use symphonia::core::meta::MetadataOptions;
use symphonia::core::probe::Hint;

const CLOCK_LEAD_MS: u64 = 50;

fn f32_bits(v: f32) -> u32 {
    v.to_bits()
}

fn bits_f32(v: u32) -> f32 {
    f32::from_bits(v)
}

struct Clock {
    origin_ms: u64,
    accum: Duration,
    running: bool,
    since: Instant,
    lead: Duration,
}

impl Clock {
    fn new() -> Self {
        Clock {
            origin_ms: 0,
            accum: Duration::ZERO,
            running: false,
            since: Instant::now(),
            lead: Duration::from_millis(CLOCK_LEAD_MS),
        }
    }

    fn start(&mut self, origin_ms: u64) {
        self.origin_ms = origin_ms;
        self.accum = Duration::ZERO;
        self.running = true;
        self.since = Instant::now() + self.lead;
    }

    fn freeze(&mut self) {
        if self.running {
            let now = Instant::now();
            if now > self.since {
                self.accum += now - self.since;
            }
            self.running = false;
        }
    }

    fn resume(&mut self) {
        if !self.running {
            self.since = Instant::now() + self.lead;
            self.running = true;
        }
    }

    fn ms(&self) -> i64 {
        let mut total = self.accum;
        if self.running {
            let now = Instant::now();
            if now > self.since {
                total += now - self.since;
            }
        }
        self.origin_ms as i64 + total.as_millis() as i64
    }
}

struct Shared {
    playing: AtomicBool,
    paused: AtomicBool,
    ended: AtomicBool,
    failed: AtomicBool,
    stop: AtomicBool,
    volume: AtomicU32,
    total_frames: AtomicU64,
    sample_rate: AtomicU32,
    // smoothed meter values, f32 bits
    level_l: AtomicU32,
    level_r: AtomicU32,
    band_l: AtomicU32,
    band_m: AtomicU32,
    band_h: AtomicU32,
    clock: Mutex<Clock>,
    event: Mutex<Option<String>>,
    last_error: Mutex<String>,
}

impl Shared {
    fn new() -> Self {
        Shared {
            playing: AtomicBool::new(false),
            paused: AtomicBool::new(false),
            ended: AtomicBool::new(false),
            failed: AtomicBool::new(false),
            stop: AtomicBool::new(false),
            volume: AtomicU32::new(f32_bits(0.5)),
            total_frames: AtomicU64::new(0),
            sample_rate: AtomicU32::new(44100),
            level_l: AtomicU32::new(0),
            level_r: AtomicU32::new(0),
            band_l: AtomicU32::new(0),
            band_m: AtomicU32::new(0),
            band_h: AtomicU32::new(0),
            clock: Mutex::new(Clock::new()),
            event: Mutex::new(None),
            last_error: Mutex::new(String::new()),
        }
    }

    fn set_event(&self, text: &str) {
        if let Ok(mut e) = self.event.lock() {
            // Keep the first unconsumed event; "ended" must not be lost.
            if e.is_none() {
                *e = Some(text.to_string());
            }
        }
    }

    fn set_error(&self, text: String) {
        if let Ok(mut e) = self.last_error.lock() {
            *e = text.clone();
        }
        self.failed.store(true, Ordering::Relaxed);
        self.set_event(&format!("error:{text}"));
    }
}

struct Playing {
    _stream: cpal::Stream,
    thread: Option<JoinHandle<()>>,
    path: String,
    total_ms: i64,
}

#[pyclass(unsendable, name = "Engine")]
struct Engine {
    shared: Arc<Shared>,
    device_name: String,
    out_rate: u32,
    out_bits: u32,
    out_channels: u32,
    current: Option<Playing>,
}

impl Engine {
    fn shutdown(&mut self) {
        self.shared.stop.store(true, Ordering::SeqCst);
        self.shared.playing.store(false, Ordering::SeqCst);
        if let Ok(mut c) = self.shared.clock.lock() {
            c.freeze();
        }
        if let Some(mut p) = self.current.take() {
            if let Some(t) = p.thread.take() {
                let _ = t.join();
            }
            // _stream drops here, which stops the device.
        }
    }

    fn total_ms(&self) -> i64 {
        let rate = self.shared.sample_rate.load(Ordering::Relaxed) as i64;
        let frames = self.shared.total_frames.load(Ordering::Relaxed) as i64;
        if rate <= 0 || frames <= 0 {
            -1
        } else {
            frames * 1000 / rate
        }
    }
}

#[pymethods]
impl Engine {
    #[new]
    fn new() -> Self {
        Engine {
            shared: Arc::new(Shared::new()),
            device_name: String::new(),
            out_rate: 44100,
            out_bits: 16,
            out_channels: 2,
            current: None,
        }
    }

    fn set_device_name(&mut self, name: &str) {
        if name != self.device_name {
            self.shutdown();
            self.device_name = name.to_string();
        }
    }

    fn set_extra_devices(&mut self, _names: Vec<String>) {
        // v1 is single-output; AudioEngine keeps us off this path when extras
        // are configured.
    }

    fn set_output_format(&mut self, rate: u32, bits: u32, channels: u32) {
        self.out_rate = rate.max(1);
        self.out_bits = bits.max(1);
        self.out_channels = channels.max(1);
    }

    fn play(&mut self, path: &str, start_ms: u64) -> PyResult<bool> {
        self.shutdown();
        self.shared.ended.store(false, Ordering::SeqCst);
        self.shared.failed.store(false, Ordering::SeqCst);
        self.shared.stop.store(false, Ordering::SeqCst);
        if let Ok(mut e) = self.shared.last_error.lock() {
            e.clear();
        }

        match self.try_play(path, start_ms) {
            Ok(()) => Ok(true),
            Err(err) => {
                self.shared.set_error(err);
                Ok(false)
            }
        }
    }

    fn stop(&mut self) {
        self.shutdown();
        self.shared.ended.store(false, Ordering::SeqCst);
    }

    fn pause(&mut self) {
        self.shared.paused.store(true, Ordering::SeqCst);
        if let Ok(mut c) = self.shared.clock.lock() {
            c.freeze();
        }
    }

    fn resume(&mut self) {
        self.shared.paused.store(false, Ordering::SeqCst);
        if !self.shared.ended.load(Ordering::Relaxed) {
            if let Ok(mut c) = self.shared.clock.lock() {
                c.resume();
            }
        }
    }

    fn is_playing(&self) -> bool {
        let running = self
            .shared
            .clock
            .lock()
            .map(|c| c.running)
            .unwrap_or(false);
        self.shared.playing.load(Ordering::Relaxed)
            && !self.shared.paused.load(Ordering::Relaxed)
            && !self.shared.ended.load(Ordering::Relaxed)
            && running
    }

    fn is_paused(&self) -> bool {
        self.shared.paused.load(Ordering::Relaxed)
            && self.shared.playing.load(Ordering::Relaxed)
            && !self.shared.ended.load(Ordering::Relaxed)
    }

    fn get_time(&self) -> (i64, i64) {
        let cur = match self.shared.clock.lock() {
            Ok(c) => c.ms(),
            Err(_) => 0,
        };
        let total = self.total_ms();
        let cur = if total > 0 && cur > total { total } else { cur };
        (cur, total)
    }

    fn get_position(&self) -> f64 {
        let (cur, total) = self.get_time();
        if total <= 0 || cur < 0 {
            0.0
        } else {
            (cur as f64 / total as f64).clamp(0.0, 1.0)
        }
    }

    fn set_position(&mut self, ratio: f64) -> PyResult<bool> {
        let path = match &self.current {
            Some(p) => p.path.clone(),
            None => return Ok(false),
        };
        let total = self.total_ms();
        if total <= 0 {
            return Ok(false);
        }
        let start = (total as f64 * ratio.clamp(0.0, 1.0)) as u64;
        self.play(&path, start)
    }

    fn set_volume(&mut self, percent: u32) {
        let v = (percent.min(100) as f32 / 100.0).clamp(0.0, 1.0);
        self.shared.volume.store(f32_bits(v), Ordering::Relaxed);
    }

    fn get_level(&self) -> (f32, f32) {
        (
            bits_f32(self.shared.level_l.load(Ordering::Relaxed)),
            bits_f32(self.shared.level_r.load(Ordering::Relaxed)),
        )
    }

    fn get_spectrum_bands(&self) -> (f32, f32, f32) {
        (
            bits_f32(self.shared.band_l.load(Ordering::Relaxed)),
            bits_f32(self.shared.band_m.load(Ordering::Relaxed)),
            bits_f32(self.shared.band_h.load(Ordering::Relaxed)),
        )
    }

    fn poll_event(&self) -> Option<String> {
        self.shared.event.lock().ok().and_then(|mut e| e.take())
    }

    fn last_error(&self) -> String {
        self.shared
            .last_error
            .lock()
            .map(|e| e.clone())
            .unwrap_or_default()
    }

    fn stream_failed(&self) -> bool {
        self.shared.failed.load(Ordering::Relaxed)
    }

    fn current_name(&self) -> &'static str {
        "rust"
    }

    fn free(&mut self) {
        self.shutdown();
    }
}

impl Engine {
    fn try_play(&mut self, path: &str, start_ms: u64) -> Result<(), String> {
        let file = File::open(path).map_err(|e| format!("open: {e}"))?;
        let mss = MediaSourceStream::new(Box::new(file), Default::default());
        let mut hint = Hint::new();
        if let Some(ext) = std::path::Path::new(path).extension() {
            hint.with_extension(&ext.to_string_lossy());
        }
        let probed = symphonia::default::get_probe()
            .format(
                &hint,
                mss,
                &FormatOptions::default(),
                &MetadataOptions::default(),
            )
            .map_err(|e| format!("probe: {e}"))?;
        let mut format = probed.format;
        let track = format
            .default_track()
            .ok_or_else(|| "no audio track".to_string())?;
        let track_id = track.id;
        let params = track.codec_params.clone();
        let file_rate = params
            .sample_rate
            .ok_or_else(|| "unknown sample rate".to_string())?;
        let file_ch = params
            .channels
            .map(|c| c.count())
            .ok_or_else(|| "unknown channel layout".to_string())?;
        if file_ch != 1 && file_ch != 2 {
            return Err(format!("{file_ch} channels (v1 plays mono/stereo)"));
        }
        let n_frames = params.n_frames.unwrap_or(0);

        let (device, out_ch, out_rate) = self.open_device(file_rate)?;

        let cfg = StreamConfig {
            channels: out_ch as u16,
            sample_rate: SampleRate(out_rate),
            buffer_size: cpal::BufferSize::Default,
        };

        self.shared
            .sample_rate
            .store(file_rate, Ordering::Relaxed);
        self.shared
            .total_frames
            .store(n_frames, Ordering::Relaxed);

        let capacity = (out_rate as usize) * (out_ch as usize) * 2; // ~1 s
        let (producer, consumer) = rtrb::RingBuffer::<f32>::new(capacity);

        let stream = self.build_stream(&device, &cfg, consumer, out_ch, out_rate)?;
        stream.play().map_err(|e| format!("stream play: {e}"))?;

        let shared = Arc::clone(&self.shared);
        let path_owned = path.to_string();
        let in_ch = file_ch as u32;
        let thread = std::thread::Builder::new()
            .name("dem_audio_decoder".into())
            .spawn(move || {
                decode_loop(
                    &path_owned,
                    track_id,
                    start_ms,
                    file_rate,
                    out_rate,
                    in_ch,
                    out_ch,
                    producer,
                    shared,
                );
            })
            .map_err(|e| format!("decoder thread: {e}"))?;

        {
            let mut clock = self.shared.clock.lock().map_err(|_| "clock".to_string())?;
            clock.start(start_ms);
        }
        self.shared.paused.store(false, Ordering::SeqCst);
        self.shared.playing.store(true, Ordering::SeqCst);
        self.shared.ended.store(false, Ordering::SeqCst);

        self.current = Some(Playing {
            _stream: stream,
            thread: Some(thread),
            path: path.to_string(),
            total_ms: if file_rate > 0 && n_frames > 0 {
                (n_frames * 1000 / file_rate as u64) as i64
            } else {
                -1
            },
        });
        Ok(())
    }

    fn open_device(&self, _file_rate: u32) -> Result<(cpal::Device, u32, u32), String> {
        let host = cpal::default_host();
        let device = if self.device_name.is_empty() {
            host.default_output_device()
                .ok_or_else(|| "no default output device".to_string())?
        } else {
            resolve_device(&host, &self.device_name)
                .ok_or_else(|| format!("device '{}' not found", self.device_name))?
        };

        // Prefer the device's own default format: that is what WASAPI mixes at,
        // and asking for the file's rate can fail on shared-mode endpoints.
        // Anything that does not match the file rate is resampled in the
        // decoder thread (linear, v1).
        let mut best: Option<(u32, u32)> = None;
        if let Ok(default) = device.default_output_config() {
            let ch = default.channels() as u32;
            if default.sample_format() == SampleFormat::F32 && (ch == 1 || ch == 2) {
                best = Some((ch, default.sample_rate().0));
            }
        }
        if best.is_none() {
            if let Ok(configs) = device.supported_output_configs() {
                for c in configs {
                    let ch = c.channels() as u32;
                    if c.sample_format() == SampleFormat::F32 && (ch == 1 || ch == 2) {
                        let rate = if _file_rate >= c.min_sample_rate().0
                            && _file_rate <= c.max_sample_rate().0
                        {
                            _file_rate
                        } else {
                            c.max_sample_rate().0.clamp(8000, 48000)
                        };
                        best = Some((ch, rate));
                        break;
                    }
                }
            }
        }
        best.map(|(ch, rate)| (device, ch, rate))
            .ok_or_else(|| "no f32 output config on this device".to_string())
    }

    fn build_stream(
        &self,
        device: &cpal::Device,
        cfg: &StreamConfig,
        mut consumer: rtrb::Consumer<f32>,
        out_ch: u32,
        rate: u32,
    ) -> Result<cpal::Stream, String> {
        let shared = Arc::clone(&self.shared);
        let channels = out_ch as usize;

        // One-pole band split for the text meter. State lives in the callback.
        let k_low = 1.0 - (-2.0 * std::f64::consts::PI * 200.0 / rate as f64).exp();
        let k_high = 1.0 - (-2.0 * std::f64::consts::PI * 4000.0 / rate as f64).exp();
        let mut low: f32 = 0.0;
        let mut high_lp: f32 = 0.0;
        let mut smooth_l = 0.0f32;
        let mut smooth_m = 0.0f32;
        let mut smooth_h = 0.0f32;
        let mut smooth_v = 0.0f32;

        let err_fn = |e| eprintln!("[dem_audio] stream error: {e}");

        let stream = device
            .build_output_stream(
                cfg,
                move |data: &mut [f32], _| {
                    let paused = shared.paused.load(Ordering::Relaxed);
                    let ended = shared.ended.load(Ordering::Relaxed);
                    let vol = bits_f32(shared.volume.load(Ordering::Relaxed));

                    if paused || ended {
                        for s in data.iter_mut() {
                            *s = 0.0;
                        }
                        return;
                    }

                    let mut idx = 0;
                    while idx < data.len() {
                        match consumer.pop() {
                            Ok(s) => {
                                data[idx] = s * vol;
                                idx += 1;
                            }
                            Err(_) => {
                                for s in data[idx..].iter_mut() {
                                    *s = 0.0;
                                }
                                break;
                            }
                        }
                    }

                    // Meter on the dry signal (volume 0 still moves the bars).
                    let mut sum_l = 0.0f64;
                    let mut sum_r = 0.0f64;
                    let mut peak = 0.0f32;
                    let mut low_sum = 0.0f32;
                    let mut mid_sum = 0.0f32;
                    let mut high_sum = 0.0f32;
                    let mut frames = 0usize;
                    let raw = consumer_frames(&data, channels);
                    for (l, r) in raw {
                        let mono = (l + r) * 0.5;
                        low += (mono - low) * k_low as f32;
                        high_lp += (mono - high_lp) * k_high as f32;
                        let high = mono - high_lp;
                        let mid = mono - low - high;
                        low_sum += low * low;
                        mid_sum += mid * mid;
                        high_sum += high * high;
                        sum_l += (l * l) as f64;
                        sum_r += (r * r) as f64;
                        peak = peak.max(l.abs()).max(r.abs());
                        frames += 1;
                    }
                    let _ = peak;
                    if frames > 0 {
                        let a = 0.3f32;
                        let rms = |s: f32| (s / frames as f32).sqrt().min(1.0);
                        let l = ((sum_l / frames as f64).sqrt() as f32).min(1.0);
                        let r = ((sum_r / frames as f64).sqrt() as f32).min(1.0);
                        smooth_v = smooth_v + (l.max(r) - smooth_v) * a;
                        smooth_l = smooth_l + (rms(low_sum) - smooth_l) * a;
                        smooth_m = smooth_m + (rms(mid_sum) - smooth_m) * a;
                        smooth_h = smooth_h + (rms(high_sum) - smooth_h) * a;
                        shared.level_l.store(f32_bits(l), Ordering::Relaxed);
                        shared.level_r.store(f32_bits(r), Ordering::Relaxed);
                        shared.band_l.store(f32_bits(smooth_l), Ordering::Relaxed);
                        shared.band_m.store(f32_bits(smooth_m), Ordering::Relaxed);
                        shared.band_h.store(f32_bits(smooth_h), Ordering::Relaxed);
                    }
                },
                err_fn,
                None,
            )
            .map_err(|e| format!("build stream: {e}"))?;
        Ok(stream)
    }
}

/// Interleave-agnostic view: yields (left, right) from the buffer we just
/// filled. Mono duplicates; anything else keeps the first two channels.
fn consumer_frames(data: &[f32], channels: usize) -> impl Iterator<Item = (f32, f32)> + '_ {
    data.chunks(channels).map(move |frame| match frame.len() {
        0 => (0.0, 0.0),
        1 => (frame[0], frame[0]),
        _ => (frame[0], frame[1]),
    })
}

fn resolve_device(host: &cpal::Host, name: &str) -> Option<cpal::Device> {
    // The settings store miniaudio indices ("0", "2"). cpal enumerates the same
    // WASAPI endpoints, so the index is a reasonable guess; a name match wins.
    if let Ok(devices) = host.output_devices() {
        let list: Vec<cpal::Device> = devices.collect();
        if let Ok(idx) = name.parse::<usize>() {
            if let Some(d) = list.get(idx) {
                return Some(d.clone());
            }
        }
        for d in &list {
            if d.name().map(|n| n == name).unwrap_or(false) {
                return Some(d.clone());
            }
        }
    }
    None
}

#[allow(clippy::too_many_arguments)]
fn decode_loop(
    path: &str,
    track_id: u32,
    start_ms: u64,
    in_rate: u32,
    out_rate: u32,
    in_ch: u32,
    out_ch: u32,
    mut producer: rtrb::Producer<f32>,
    shared: Arc<Shared>,
) {
    let result = decode_file(
        path,
        track_id,
        start_ms,
        in_rate,
        out_rate,
        in_ch,
        out_ch,
        &mut producer,
        &shared,
    );
    if let Err(e) = result {
        if !shared.stop.load(Ordering::Relaxed) {
            shared.set_error(e);
        }
    }
    if !shared.stop.load(Ordering::Relaxed) {
        shared.ended.store(true, Ordering::Relaxed);
        shared.playing.store(false, Ordering::Relaxed);
        if let Ok(mut c) = shared.clock.lock() {
            c.freeze();
        }
        shared.set_event("ended");
    }
}

fn decode_file(
    path: &str,
    track_id: u32,
    start_ms: u64,
    in_rate: u32,
    out_rate: u32,
    in_ch: u32,
    out_ch: u32,
    producer: &mut rtrb::Producer<f32>,
    shared: &Arc<Shared>,
) -> Result<(), String> {
    let file = File::open(path).map_err(|e| format!("open: {e}"))?;
    let mss = MediaSourceStream::new(Box::new(file), Default::default());
    let mut hint = Hint::new();
    if let Some(ext) = std::path::Path::new(path).extension() {
        hint.with_extension(&ext.to_string_lossy());
    }
    let probed = symphonia::default::get_probe()
        .format(
            &hint,
            mss,
            &FormatOptions::default(),
            &MetadataOptions::default(),
        )
        .map_err(|e| format!("probe: {e}"))?;
    let mut format = probed.format;
    let params = match format.tracks().iter().find(|t| t.id == track_id) {
        Some(t) => t.codec_params.clone(),
        None => return Err("track vanished".into()),
    };
    let mut decoder = symphonia::default::get_codecs()
        .make(&params, &DecoderOptions::default())
        .map_err(|e| format!("decoder: {e}"))?;

    // Accurate seek when the format supports it; otherwise skip samples.
    let mut skip_samples = 0u64;
    if start_ms > 0 {
        let target = symphonia::core::units::Time {
            seconds: start_ms / 1000,
            frac: (start_ms % 1000) as f64 / 1000.0,
        };
        let seeked = format
            .seek(
                symphonia::core::formats::SeekMode::Accurate,
                symphonia::core::formats::SeekTo::Time {
                    time: target,
                    track_id: Some(track_id),
                },
            )
            .is_ok();
        if !seeked {
            skip_samples = start_ms * in_rate as u64 / 1000 * in_ch as u64;
        }
    }

    // Linear resampler state: `pending` holds mapped frames (out_ch
    // interleaved), `pos` is the fractional read position in frames. When the
    // rates match, step is 1.0 and this is a straight copy.
    let step = if out_rate == 0 {
        1.0
    } else {
        in_rate as f64 / out_rate as f64
    };
    let mut pos = 0.0f64;
    let mut pending: Vec<f32> = Vec::with_capacity(32768);

    loop {
        if shared.stop.load(Ordering::Relaxed) {
            return Ok(());
        }
        let packet = match format.next_packet() {
            Ok(p) => p,
            Err(symphonia::core::errors::Error::IoError(ref e))
                if e.kind() == std::io::ErrorKind::UnexpectedEof =>
            {
                return Ok(())
            }
            Err(symphonia::core::errors::Error::ResetRequired) => return Ok(()),
            Err(e) => return Err(format!("read: {e}")),
        };
        if packet.track_id() != track_id {
            continue;
        }
        let decoded = match decoder.decode(&packet) {
            Ok(d) => d,
            Err(symphonia::core::errors::Error::DecodeError(_)) => continue,
            Err(e) => return Err(format!("decode: {e}")),
        };
        if decoded.frames() == 0 {
            continue;
        }
        let spec = *decoded.spec();
        let mut sbuf = SampleBuffer::<f32>::new(decoded.capacity() as u64, spec);
        sbuf.copy_interleaved_ref(decoded);
        let samples = sbuf.samples();

        let start = (skip_samples as usize).min(samples.len());
        skip_samples -= start as u64;
        append_mapped(
            &mut pending,
            &samples[start..],
            in_ch as usize,
            out_ch as usize,
        );
        if !drain_pending(
            &mut pending,
            &mut pos,
            step,
            out_ch as usize,
            producer,
            shared,
        ) {
            return Ok(());
        }
    }
}

fn append_mapped(dst: &mut Vec<f32>, src: &[f32], in_ch: usize, out_ch: usize) {
    match (in_ch, out_ch) {
        (1, 1) | (2, 2) => dst.extend_from_slice(src),
        (1, 2) => {
            for &s in src {
                dst.push(s);
                dst.push(s);
            }
        }
        (2, 1) => {
            for f in src.chunks_exact(2) {
                dst.push((f[0] + f[1]) * 0.5);
            }
        }
        _ => {}
    }
}

fn drain_pending(
    pending: &mut Vec<f32>,
    pos: &mut f64,
    step: f64,
    ch: usize,
    producer: &mut rtrb::Producer<f32>,
    shared: &Arc<Shared>,
) -> bool {
    let frames = pending.len() / ch;
    while *pos + 1.0 < frames as f64 {
        let i = pos.floor() as usize;
        let frac = (*pos - i as f64) as f32;
        for c in 0..ch {
            let a = pending[i * ch + c];
            let b = pending[(i + 1) * ch + c];
            if !push_sample(producer, a + (b - a) * frac, shared) {
                return false;
            }
        }
        *pos += step;
    }
    let consumed = pos.floor().max(0.0) as usize;
    if consumed > 0 {
        let drop = (consumed * ch).min(pending.len());
        pending.drain(..drop);
        *pos -= (drop / ch) as f64;
    }
    true
}

fn push_sample(producer: &mut rtrb::Producer<f32>, s: f32, shared: &Arc<Shared>) -> bool {
    loop {
        if shared.stop.load(Ordering::Relaxed) {
            return false;
        }
        match producer.push(s) {
            Ok(()) => return true,
            Err(_) => std::thread::sleep(Duration::from_millis(2)),
        }
    }
}

#[pymodule]
fn dem_audio(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Engine>()?;
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}

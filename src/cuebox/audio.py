"""FFmpeg/ffprobe audio probing, energy hook detection, LUFS measurement, and clipping."""

from __future__ import annotations

from array import array
import json
import math
from operator import mul
from pathlib import Path
import re
import subprocess
from typing import Any

LUFS_RE = re.compile(r"^\s*I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", re.M)
LRA_RE = re.compile(r"^\s*LRA:\s*(-?\d+(?:\.\d+)?)\s*LU", re.M)
PEAK_RE = re.compile(r"^\s*Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", re.M)

_SUMPROD = getattr(math, "sumprod", None)


def _dot(a: Any, b: Any) -> float:
    """Fast dot product using C-level math.sumprod (Python 3.12+) with stdlib fallback."""
    if _SUMPROD is not None:
        return float(_SUMPROD(a, b))
    return float(sum(map(mul, a, b)))


def probe_audio(path: Path | str) -> dict[str, Any]:
    """Read duration, sample rate, channels, and metadata tags using ffprobe."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration:format_tags:stream=sample_rate,channels,codec_type",
        "-of", "json",
        str(path),
    ]
    raw = subprocess.check_output(cmd, text=True)
    data = json.loads(raw)
    fmt = data.get("format") or {}
    audio_stream = next((s for s in data.get("streams") or [] if s.get("codec_type") == "audio"), {})
    tags_raw = fmt.get("tags") or {}
    tags = {str(k).lower(): str(v) for k, v in tags_raw.items()}
    duration = float(fmt["duration"]) if fmt.get("duration") else None
    sample_rate = int(audio_stream["sample_rate"]) if audio_stream.get("sample_rate") else None
    channels = int(audio_stream["channels"]) if audio_stream.get("channels") else None
    return {
        "duration": round(duration, 3) if duration is not None else None,
        "sample_rate": sample_rate,
        "channels": channels,
        "tags": tags,
    }


def _decode_mono_s16(path: Path | str, sr: int = 8000, af: str | None = None) -> array:
    cmd = ["ffmpeg", "-v", "error", "-i", str(path)]
    if af:
        cmd.extend(["-af", af])
    cmd.extend(["-ac", "1", "-ar", str(sr), "-f", "s16le", "pipe:1"])
    raw = subprocess.check_output(cmd)
    samples = array("h")
    samples.frombytes(raw)
    return samples


def _rms_db(samples: array, start: int, end: int) -> float:
    n = end - start
    if n <= 0:
        return -90.0
    chunk = samples if (start == 0 and end == len(samples)) else memoryview(samples)[start:end]
    s = _dot(chunk, chunk)
    rms = math.sqrt(s / n) / 32768.0
    if rms <= 1e-9:
        return -90.0
    return 20.0 * math.log10(rms)


def detect_hook_window(path: Path | str, window_seconds: float = 15.0) -> tuple[float, float]:
    """Find the highest-energy contiguous window (Hook Window) using 1-second RMS energy."""
    sr = 4000
    samples = _decode_mono_s16(path, sr=sr)
    return _hook_from_samples(samples, sr=sr, window_seconds=window_seconds)


def _hook_from_samples(samples: array, sr: int, window_seconds: float = 15.0) -> tuple[float, float]:
    total_seconds = len(samples) // sr
    if total_seconds <= 0:
        return 0.0, 0.0

    win = max(1, min(int(round(window_seconds)), total_seconds))
    mv = memoryview(samples)
    inv_sr = 1.0 / sr
    energies: list[float] = []
    for sec in range(total_seconds):
        chunk = mv[sec * sr : (sec + 1) * sr]
        energies.append(math.sqrt(_dot(chunk, chunk) * inv_sr))

    if total_seconds <= win:
        return 0.0, float(total_seconds)

    best_start = 0
    window_sum = sum(energies[:win])
    best_sum = window_sum
    for start in range(1, total_seconds - win + 1):
        window_sum += energies[start + win - 1] - energies[start - 1]
        if window_sum > best_sum:
            best_sum = window_sum
            best_start = start

    return float(best_start), float(best_start + win)


def _compute_onset_flux(samples: array, sr: int, max_sec: float | None = None) -> tuple[list[float], float]:
    """Compute 10 ms positive energy-flux envelope and hop duration in seconds."""
    hop = max(1, int(round(sr * 0.01)))
    max_samples = len(samples) if max_sec is None else min(len(samples), int(sr * max_sec))
    n_frames = max_samples // hop
    if n_frames < 100:
        return [], hop / sr
    mv = memoryview(samples)
    inv_hop = 1.0 / hop
    env: list[float] = [0.0] * n_frames
    for i in range(n_frames):
        st = i * hop
        chunk = mv[st : st + hop]
        env[i] = math.sqrt(_dot(chunk, chunk) * inv_hop)
    flux = [0.0] + [max(0.0, env[i] - env[i - 1]) for i in range(1, n_frames)]
    return flux, hop / sr


def _fold_nonzero_phase(
    nonzero: list[tuple[float, float]],
    bpm: float,
) -> tuple[float, float]:
    """Fold pre-filtered (time_sec, flux_val) pairs onto one beat, returning (offset_sec, sharpness)."""
    spb = 60.0 / bpm
    bins = max(20, int(round(spb / 0.01)))
    folded = [0.0] * bins
    scale = bins / spb
    for t, v in nonzero:
        b = int((t % spb) * scale) % bins
        folded[b] += v
    mean_v = sum(folded) / bins
    best_bin = max(range(bins), key=lambda b: folded[b])
    sharpness = (folded[best_bin] / mean_v) if mean_v > 1e-9 else 0.0
    return round((best_bin / bins) * spb, 3), sharpness


def _fold_beat_phase(
    flux: list[float],
    hop_sec: float,
    bpm: float,
    start_idx: int = 0,
    end_idx: int | None = None,
) -> tuple[float, float]:
    """Fold flux[start_idx:end_idx] onto one beat (anchored at t=0), returning (offset_sec, sharpness)."""
    hi = len(flux) if end_idx is None else min(len(flux), end_idx)
    lo = max(0, start_idx)
    nonzero = [(i * hop_sec, v) for i in range(lo, hi) if (v := flux[i]) > 0.0]
    return _fold_nonzero_phase(nonzero, bpm)


def _refine_bpm_from_flux(
    flux: list[float],
    hop_sec: float,
    bpm: float,
    radius: float = 1.0,
) -> tuple[float, float, float]:
    """Scan [bpm-radius, bpm+radius] in 0.1 BPM steps on kick flux to catch inaccurate BPM."""
    if not flux or bpm <= 30.0 or bpm >= 260.0:
        return bpm, 0.0, 0.0
    nonzero = [(i * hop_sec, v) for i, v in enumerate(flux) if v > 0.0]
    if not nonzero:
        return bpm, 0.0, 0.0
    _, orig_sharp = _fold_nonzero_phase(nonzero, bpm)
    steps = max(1, int(round(radius * 10)))
    candidates = [round(bpm + d * 0.1, 1) for d in range(-steps, steps + 1)]
    int_bpm = float(round(bpm))
    if int_bpm not in candidates:
        candidates.append(int_bpm)

    best_bpm = bpm
    best_sharp = orig_sharp
    int_sharp = orig_sharp
    for cand in candidates:
        if cand <= 30.0 or cand >= 260.0:
            continue
        _, sh = _fold_nonzero_phase(nonzero, cand)
        if cand == int_bpm:
            int_sharp = sh
        if sh > best_sharp:
            best_sharp = sh
            best_bpm = cand

    # Prefer exact integer BPM when it achieves >=96% of peak sharpness
    if int_sharp >= best_sharp * 0.96 and int_sharp >= orig_sharp * 1.12:
        best_bpm = int_bpm
        best_sharp = int_sharp

    if best_sharp >= orig_sharp * 1.15 and abs(best_bpm - bpm) >= 0.08:
        return round(best_bpm, 2), best_sharp, orig_sharp
    return bpm, orig_sharp, orig_sharp


def _estimate_bpm_from_flux(
    flux: list[float],
    hop_sec: float,
    min_bpm: float = 60.0,
    max_bpm: float = 200.0,
) -> float | None:
    """Estimate BPM from onset flux using lag autocorrelation, or None when not periodic."""
    n = len(flux)
    if n < 100:
        return None
    min_lag = max(1, int(round(60.0 / (max_bpm * hop_sec))))
    max_lag = min(n - 1, int(round(60.0 / (min_bpm * hop_sec))))
    if min_lag >= max_lag:
        return None

    prefix_sq = [0.0] * (n + 1)
    acc = 0.0
    for i, v in enumerate(flux):
        acc += v * v
        prefix_sq[i + 1] = acc
    total_energy = acc
    if total_energy <= 1e-9:
        return None

    scored: list[tuple[float, int]] = []
    for lag in range(min_lag, max_lag + 1):
        limit = n - lag
        e1 = prefix_sq[limit]
        e2 = total_energy - prefix_sq[lag]
        if e1 <= 1e-9 or e2 <= 1e-9:
            continue
        num = _dot(flux[:limit], flux[lag:])
        corr = num / math.sqrt(e1 * e2)
        scored.append((corr, lag))
    if not scored:
        return None
    scored.sort(key=lambda pair: pair[0], reverse=True)
    best_corr, best_lag = scored[0]
    if best_corr < 0.25:
        return None

    # Prefer the true pulse over a double-period lag when scores are close.
    chosen_lag = best_lag
    for corr, lag in sorted(scored, key=lambda pair: pair[1]):
        if lag >= chosen_lag:
            break
        if corr >= best_corr * 0.88 and chosen_lag >= 2 * lag - 2:
            chosen_lag = lag
            break
    coarse_bpm = 60.0 / (chosen_lag * hop_sec)
    refined, _, _ = _refine_bpm_from_flux(flux, hop_sec, coarse_bpm, radius=3.0)
    return round(refined, 2)


def _pick_active_window(flux: list[float], lo: int, hi: int, win: int) -> tuple[int, int]:
    """Pick the highest-energy sub-window of length `win` inside flux[lo:hi]."""
    if hi - lo <= win:
        return lo, hi
    cur = sum(flux[lo : lo + win])
    best_s = cur
    best_i = lo
    for i in range(lo + 1, hi - win + 1):
        cur += flux[i + win - 1] - flux[i - 1]
        if cur > best_s:
            best_s = cur
            best_i = i
    return best_i, best_i + win


def _estimate_beat_offset(samples: array, sr: int, bpm: float | None) -> float | None:
    """Estimate first-beat phase offset (seconds) by folding 10 ms onset energy over one beat."""
    if not bpm or bpm <= 30.0 or bpm >= 260.0:
        return None
    flux, hop_sec = _compute_onset_flux(samples, sr, max_sec=120.0)
    if not flux:
        return None
    off, _ = _fold_beat_phase(flux, hop_sec, bpm)
    return off


def _estimate_beat_drift(samples: array, sr: int, bpm: float | None) -> float | None:
    """Compare early vs late active-drum windows to detect fractional BPM drift without break false positives."""
    if not bpm or bpm <= 30.0 or bpm >= 260.0 or len(samples) < sr * 100:
        return None
    flux, hop_sec = _compute_onset_flux(samples, sr)
    if len(flux) < 10000:
        return None
    return _estimate_beat_drift_from_flux(flux, hop_sec, bpm)


def _estimate_beat_drift_from_flux(flux: list[float], hop_sec: float, bpm: float) -> float | None:
    """Compare early vs late active 45s windows in flux (both anchored to t=0)."""
    n = len(flux)
    win = int(round(45.0 / hop_sec))
    if n < int(round(100.0 / hop_sec)) or win <= 0:
        return None
    mid = n // 2
    s1, e1 = _pick_active_window(flux, 0, mid, win)
    s2, e2 = _pick_active_window(flux, mid, n, win)
    off1, _ = _fold_beat_phase(flux, hop_sec, bpm, s1, e1)
    off2, _ = _fold_beat_phase(flux, hop_sec, bpm, s2, e2)
    spb = 60.0 / bpm
    diff = ((off2 - off1 + spb / 2.0) % spb) - spb / 2.0
    return round(diff, 3)


def align_start_to_beat(path: Path | str, start: float, bpm: float) -> tuple[float, float]:
    """Snap a requested clip start (seconds) to the nearest kick-verified beat onset >= 0."""
    sr = 8000
    kick = _decode_mono_s16(path, sr=sr, af="lowpass=f=180")
    if _rms_db(kick, 0, len(kick)) <= -55.0:
        kick = _decode_mono_s16(path, sr=sr)
    flux, hop_sec = _compute_onset_flux(kick, sr, max_sec=180.0)
    if not flux:
        return round(max(0.0, start), 3), 0.0
    eff_bpm, _, _ = _refine_bpm_from_flux(flux, hop_sec, bpm)
    offset, _ = _fold_beat_phase(flux, hop_sec, eff_bpm)
    spb = 60.0 / eff_bpm
    if start <= 1e-6:
        return round(offset, 3), offset
    k = round((start - offset) / spb)
    aligned = max(0.0, offset + k * spb)
    return round(aligned, 3), offset


def _decode_ebur128_and_mono(
    path: Path | str, sr: int = 8000
) -> tuple[float | None, float | None, float | None, array, array]:
    """Single-pass decode: run ebur128=peak=true and emit full-band mono + 180Hz kick PCM."""
    cmd = [
        "ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
        "-filter_complex",
        f"[0:a:0]asplit=3[e][m][lp];"
        f"[e]ebur128=peak=true[en];"
        f"[m]aresample={sr},aformat=channel_layouts=mono[mo];"
        f"[lp]aresample={sr},aformat=channel_layouts=mono,lowpass=f=180[ki];"
        f"[mo][ki]amerge=inputs=2[out]",
        "-map", "[en]", "-f", "null", "-",
        "-map", "[out]", "-ac", "2", "-f", "s16le", "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=True)
    stderr = proc.stderr.decode("utf-8", errors="replace")
    lufs_m = LUFS_RE.findall(stderr)
    lra_m = LRA_RE.findall(stderr)
    peak_m = PEAK_RE.findall(stderr)
    lufs = float(lufs_m[-1]) if lufs_m else None
    lra = float(lra_m[-1]) if lra_m else None
    peak_db = float(peak_m[-1]) if peak_m else None
    inter = array("h")
    inter.frombytes(proc.stdout)
    return lufs, lra, peak_db, inter[0::2], inter[1::2]


def _analyze_mid_slice_bands(
    path: Path | str, mono_samples: array, mono_sr: int, duration: float
) -> tuple[float, bool, float | None, str | None]:
    """Single 60s decode emitting 3 bands (mid 300-3400, sub <120, high >3000) for vocal + spectral tone."""
    if duration < 8.0 or len(mono_samples) < mono_sr * 8:
        return 0.0, False, None, None
    start_s = max(0.0, (duration - 60.0) / 2.0)
    dur_s = min(60.0, duration)
    band_sr = 16000
    cmd = [
        "ffmpeg", "-v", "error",
        "-ss", f"{start_s:.2f}", "-t", f"{dur_s:.2f}",
        "-i", str(path),
        "-filter_complex",
        "[0:a:0]aresample=16000,aformat=channel_layouts=mono,asplit=3[b0][b1][b2];"
        "[b0]highpass=f=300,lowpass=f=3400[mid];"
        "[b1]lowpass=f=120[sub];"
        "[b2]highpass=f=3000[hi];"
        "[mid][sub][hi]amerge=inputs=3[out]",
        "-map", "[out]", "-ar", str(band_sr), "-ac", "3", "-f", "s16le", "pipe:1",
    ]
    raw = subprocess.check_output(cmd)
    inter = array("h")
    inter.frombytes(raw)
    n_frames = len(inter) // 3
    if n_frames < band_sr * 4:
        return 0.0, False, None, None

    mid_ch = inter[0::3]
    sub_ch = inter[1::3]
    hi_ch = inter[2::3]

    sub_db = _rms_db(sub_ch, 0, len(sub_ch))
    hi_db = _rms_db(hi_ch, 0, len(hi_ch))
    gap: float | None = None
    tone: str | None = None
    if not (sub_db <= -80.0 and hi_db <= -80.0):
        gap = round(sub_db - hi_db, 1)
        tone = "bright" if gap <= 11.5 else ("balanced" if gap <= 15.0 else "dark")

    # Compare mid-band energy against full-band mono slice
    st_idx = int(start_s * mono_sr)
    en_idx = min(len(mono_samples), st_idx + int(dur_s * mono_sr))
    full_db = _rms_db(mono_samples, st_idx, en_idx)
    mid_db = _rms_db(mid_ch, 0, len(mid_ch))
    if full_db <= -80.0:
        return 0.0, False, gap, tone
    mid_ratio = 10.0 ** ((mid_db - full_db) / 20.0)

    hop = band_sr // 4  # 250 ms
    n_f = len(mid_ch) // hop
    if n_f < 8:
        return round(mid_ratio, 3), mid_ratio >= 0.42, gap, tone
    frame_dbs = [_rms_db(mid_ch, i * hop, (i + 1) * hop) for i in range(n_f)]
    active = [d for d in frame_dbs if d > -45.0]
    if len(active) < 6:
        return round(mid_ratio, 3), False, gap, tone
    mod_score = sum(abs(active[i] - active[i - 1]) for i in range(1, len(active))) / (len(active) - 1)
    score = min(1.0, max(0.0, (mid_ratio - 0.15) * 1.4 + max(0.0, mod_score - 1.2) * 0.08))
    return round(score, 3), score >= 0.48, gap, tone


def _suggest_highlight(rms_4s: list[float], hook_start: float, duration: float, target_dur: float = 168.0) -> dict[str, float] | None:
    """For long tracks (>205s), recommend a high-energy highlight window (~168s) containing the hook."""
    if duration <= 205.0 or len(rms_4s) < 12:
        return None
    win_blocks = max(10, min(len(rms_4s), int(round(target_dur / 4.0))))
    if win_blocks >= len(rms_4s):
        return None

    best_score = -1e9
    best_i = 0
    for i in range(0, len(rms_4s) - win_blocks + 1):
        seg = rms_4s[i : i + win_blocks]
        mean_db = sum(seg) / len(seg)
        st_s = i * 4.0
        en_s = (i + win_blocks) * 4.0
        hook_bonus = 2.0 if (st_s <= hook_start <= en_s - 15.0) else 0.0
        # Prefer starting slightly calmer than peak (natural intro/break entry)
        entry_bonus = 1.0 if seg[0] < mean_db - 1.0 else 0.0
        score = mean_db + hook_bonus + entry_bonus
        if score > best_score:
            best_score = score
            best_i = i

    st = round(best_i * 4.0, 1)
    dur = round(min(target_dur, duration - st), 1)
    return {"start": st, "duration": dur, "end": round(st + dur, 1)}


def analyze_audio(
    path: Path | str,
    hook_seconds: float = 15.0,
    bpm: float | None = None,
) -> dict[str, Any]:
    """Measure duration, LUFS, LRA, true peak, energy profile, vocal likelihood, beat offset, and audit grade."""
    info = probe_audio(path)
    sr = 8000
    lufs, lra, peak_db, samples, kick_samples = _decode_ebur128_and_mono(path, sr=sr)
    hook_start, hook_end = _hook_from_samples(samples, sr=sr, window_seconds=hook_seconds)

    # 4-second RMS energy profile for section/drop inspection
    block = sr * 4
    n_blocks = max(1, len(samples) // block)
    rms_4s = [round(_rms_db(samples, i * block, min(len(samples), (i + 1) * block)), 1) for i in range(n_blocks)]
    active_4s = sorted(d for d in rms_4s if d > -45.0)
    if len(active_4s) >= 4:
        p20 = active_4s[int(len(active_4s) * 0.2)]
        p90 = active_4s[int(len(active_4s) * 0.9)]
        dynamic_contrast_db = round(p90 - p20, 1)
    else:
        dynamic_contrast_db = 0.0
    max_drop_jump_db = round(
        max((rms_4s[i] - rms_4s[i - 1] for i in range(1, len(rms_4s))), default=0.0), 1
    )

    duration = info["duration"] or (len(samples) / sr)
    vocal_score, likely_vocal, sub_high_gap_db, spectral_tone = _analyze_mid_slice_bands(
        path, samples, mono_sr=sr, duration=duration
    )
    use_kick = _rms_db(kick_samples, 0, len(kick_samples)) > -55.0
    beat_samples = kick_samples if use_kick else samples
    beat_channel = "kick_180hz" if use_kick else "full_band"
    detected_bpm: float | None = bpm
    beat_offset: float | None = None
    beat_drift: float | None = None
    beat_flux, hop_sec = _compute_onset_flux(beat_samples, sr=sr)
    if beat_flux:
        if bpm and 30.0 < bpm < 260.0:
            detected_bpm, _, _ = _refine_bpm_from_flux(beat_flux, hop_sec, bpm)
        elif bpm is None:
            estimate_flux = beat_flux[: max(100, int(round(120.0 / hop_sec)))]
            detected_bpm = _estimate_bpm_from_flux(estimate_flux, hop_sec)
        if detected_bpm and 30.0 < detected_bpm < 260.0:
            beat_offset, _ = _fold_beat_phase(beat_flux, hop_sec, detected_bpm)
            beat_drift = _estimate_beat_drift_from_flux(beat_flux, hop_sec, detected_bpm)
    suggested_highlight = _suggest_highlight(rms_4s, hook_start, duration)

    # Quality audit grade
    notes: list[str] = []
    grade = "PASS"
    if peak_db is not None and peak_db > 1.0 and lufs is not None and lufs > -7.5:
        grade = "REJECT"
        notes.append(f"severe clipping/brickwall (peak {peak_db:+.1f} dBFS, {lufs:.1f} LUFS)")
    elif peak_db is not None and peak_db > 0.3:
        grade = "WARN"
        notes.append(f"inter-sample clipping risk (peak {peak_db:+.1f} dBFS)")
    if lra is not None and lra < 2.5 and dynamic_contrast_db < 2.0:
        if grade == "PASS":
            grade = "WARN"
        notes.append(f"flat dynamics (LRA {lra:.1f} LU, contrast {dynamic_contrast_db:.1f} dB)")
    elif lra is not None and lra < 4.5:
        notes.append(f"tight dynamics (LRA {lra:.1f} LU < 4.5; prefer LRA >= 4.5 for breathing room)")
    if bpm and detected_bpm and abs(detected_bpm - bpm) >= 0.08:
        notes.append(f"metadata BPM {bpm} likely inaccurate -> {beat_channel} verified {detected_bpm} BPM")
    if beat_drift is not None and abs(beat_drift) >= 0.08:
        notes.append(f"beat phase drifts {beat_drift:+.3f}s over track (check exact fractional BPM)")
    if spectral_tone == "dark" and sub_high_gap_db is not None:
        notes.append(f"dark/sub-heavy tone (sub-high gap {sub_high_gap_db:.1f} dB; avoid for bright daytime visuals)")
    if likely_vocal:
        notes.append("vocals likely present (use --vocal-bgm when mixing source audio)")
    if not notes:
        notes.append("clean headroom and dynamics")

    return {
        "duration": info["duration"],
        "sample_rate": info["sample_rate"],
        "channels": info["channels"],
        "lufs": lufs,
        "lra": lra,
        "peak_dbfs": peak_db,
        "hook_start": hook_start,
        "hook_end": hook_end,
        "dynamic_contrast_db": dynamic_contrast_db,
        "max_drop_jump_db": max_drop_jump_db,
        "detected_bpm": detected_bpm,
        "beat_channel": beat_channel,
        "beat_offset_sec": beat_offset,
        "beat_drift_sec": beat_drift,
        "sub_high_gap_db": sub_high_gap_db,
        "tone": spectral_tone,
        "vocal_score": vocal_score,
        "likely_vocal": likely_vocal,
        "suggested_highlight": suggested_highlight,
        "audit_grade": grade,
        "audit_notes": notes,
        "rms_4s_db": rms_4s,
    }


def clip_audio(
    input_path: Path | str,
    output_path: Path | str,
    start: float = 0.0,
    duration: float | None = None,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    loop: bool = False,
    normalize_lufs: float | None = None,
) -> dict[str, Any]:
    """Trim/loop an audio file with optional fades and LUFS loudness normalization."""
    src = Path(input_path).resolve()
    dst = Path(output_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Input audio not found: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)

    info = probe_audio(src)
    src_dur = info["duration"] or 0.0
    target_dur = duration if duration is not None else max(0.0, src_dur - start)
    if target_dur <= 0:
        raise ValueError("Clip duration must be positive")

    cmd: list[str] = ["ffmpeg", "-v", "error", "-y"]
    if loop:
        cmd.extend(["-stream_loop", "-1"])
    if start > 0:
        cmd.extend(["-ss", f"{start:.3f}"])
    cmd.extend(["-i", str(src), "-t", f"{target_dur:.3f}"])

    filters: list[str] = []
    if fade_in > 0:
        filters.append(f"afade=t=in:st=0:d={fade_in:.3f}")
    if fade_out > 0:
        fade_start = max(0.0, target_dur - fade_out)
        filters.append(f"afade=t=out:st={fade_start:.3f}:d={fade_out:.3f}")
    applied_gain_db: float | None = None
    if normalize_lufs is not None:
        # Measure clipped segment loudness first and apply pure static gain to preserve track dynamics
        probe_cmd: list[str] = ["ffmpeg", "-hide_banner", "-nostats"]
        if loop:
            probe_cmd.extend(["-stream_loop", "-1"])
        if start > 0:
            probe_cmd.extend(["-ss", f"{start:.3f}"])
        probe_cmd.extend(["-i", str(src), "-t", f"{target_dur:.3f}"])
        probe_af = ",".join([*filters, "ebur128=peak=true"]) if filters else "ebur128=peak=true"
        probe_cmd.extend(["-af", probe_af, "-f", "null", "-"])
        p_res = subprocess.run(probe_cmd, capture_output=True, text=True, check=True)
        lufs_m = LUFS_RE.findall(p_res.stderr)
        peak_m = PEAK_RE.findall(p_res.stderr)
        if lufs_m:
            cur_lufs = float(lufs_m[-1])
            cur_peak = float(peak_m[-1]) if peak_m else 0.0
            gain_db = round(normalize_lufs - cur_lufs, 2)
            applied_gain_db = gain_db
            filters.append(f"volume={gain_db:+.2f}dB")
            if cur_peak + gain_db > -1.5:
                filters.append("alimiter=limit=-1.5dB:asc=1")
        else:
            filters.append(f"loudnorm=I={normalize_lufs:.1f}:TP=-1.5:LRA=11")

    if filters:
        cmd.extend(["-af", ",".join(filters)])

    cmd.append(str(dst))
    subprocess.run(cmd, check=True)

    out_info = probe_audio(dst)
    res = {
        "input": str(src),
        "output": str(dst),
        "start": start,
        "duration": out_info["duration"],
        "fade_in": fade_in,
        "fade_out": fade_out,
        "loop": loop,
        "normalize_lufs": normalize_lufs,
    }
    if applied_gain_db is not None:
        res["static_gain_db"] = applied_gain_db
    return res

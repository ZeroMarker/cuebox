"""FFmpeg/ffprobe audio probing, energy hook detection, LUFS measurement, and clipping."""

from __future__ import annotations

from array import array
import json
import math
from pathlib import Path
import re
import subprocess
from typing import Any

LUFS_RE = re.compile(r"^\s*I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", re.M)
PEAK_RE = re.compile(r"^\s*Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", re.M)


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


def detect_hook_window(path: Path | str, window_seconds: float = 15.0) -> tuple[float, float]:
    """Find the highest-energy contiguous window (Hook Window) using 1-second RMS energy."""
    sr = 4000
    cmd = [
        "ffmpeg", "-v", "error",
        "-i", str(path),
        "-ac", "1", "-ar", str(sr),
        "-f", "s16le", "pipe:1",
    ]
    raw = subprocess.check_output(cmd)
    samples = array("h")
    samples.frombytes(raw)
    total_seconds = len(samples) // sr
    if total_seconds <= 0:
        return 0.0, 0.0

    win = max(1, min(int(round(window_seconds)), total_seconds))
    energies: list[float] = []
    for sec in range(total_seconds):
        chunk = samples[sec * sr : (sec + 1) * sr]
        energy = sum(x * x for x in chunk) / len(chunk)
        energies.append(math.sqrt(energy))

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


def analyze_audio(path: Path | str, hook_seconds: float = 15.0) -> dict[str, Any]:
    """Measure duration, integrated LUFS, true peak, and high-energy hook window."""
    info = probe_audio(path)
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0", "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=True,
    )
    stderr = proc.stderr
    lufs_matches = LUFS_RE.findall(stderr)
    peak_matches = PEAK_RE.findall(stderr)
    lufs = float(lufs_matches[-1]) if lufs_matches else None
    peak_db = float(peak_matches[-1]) if peak_matches else None
    hook_start, hook_end = detect_hook_window(path, window_seconds=hook_seconds)

    return {
        "duration": info["duration"],
        "sample_rate": info["sample_rate"],
        "channels": info["channels"],
        "lufs": lufs,
        "peak_dbfs": peak_db,
        "hook_start": hook_start,
        "hook_end": hook_end,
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
    if normalize_lufs is not None:
        filters.append(f"loudnorm=I={normalize_lufs:.1f}:TP=-1.5:LRA=11")

    if filters:
        cmd.extend(["-af", ",".join(filters)])

    cmd.append(str(dst))
    subprocess.run(cmd, check=True)

    out_info = probe_audio(dst)
    return {
        "input": str(src),
        "output": str(dst),
        "start": start,
        "duration": out_info["duration"],
        "fade_in": fade_in,
        "fade_out": fade_out,
        "loop": loop,
        "normalize_lufs": normalize_lufs,
    }

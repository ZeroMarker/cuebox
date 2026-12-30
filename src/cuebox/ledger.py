"""Project-level BGM ledger for deduplication, blacklist checks, and style/BPM diversity tracking."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Sequence

DEFAULT_LEDGER = Path.home() / ".cuebox" / "ledger.json"
CUEBOX_DB = Path.home() / ".cuebox" / "library.db"


def load_ledger(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"used": [], "rejected": []}
    return json.loads(path.read_text(encoding="utf-8"))


def save_ledger(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def lookup_cuebox(track_id: str, db_path: Path = CUEBOX_DB) -> dict[str, Any]:
    if not db_path.exists():
        return {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        row = conn.execute(
            "SELECT title, artist, bpm, duration, mood_json, vocals, lufs FROM tracks WHERE id = ?",
            (track_id,),
        ).fetchone()
        conn.close()
        if not row:
            return {}
        moods = json.loads(row[4]) if row[4] else []
        return {
            "title": row[0],
            "artist": row[1],
            "bpm": row[2],
            "duration": round(float(row[3]), 1) if row[3] is not None else None,
            "genre": ", ".join(moods) if isinstance(moods, list) else str(moods),
            "vocal": bool(row[5]) if row[5] is not None else None,
            "lufs": row[6],
        }
    except Exception:
        return {}


def parse_opt_bool(v: str | None) -> bool | None:
    if v is None:
        return None
    low = v.strip().lower()
    if low in {"1", "true", "yes"}:
        return True
    if low in {"0", "false", "no"}:
        return False
    raise argparse.ArgumentTypeError(f"Expected true/false, got '{v}'")


def cmd_check(args: argparse.Namespace) -> int:
    data = load_ledger(args.ledger)
    used_map = {item["track_id"]: item for item in data.get("used", [])}
    rej_map = {item["track_id"]: item for item in data.get("rejected", [])}

    conflicts = 0
    for tid in args.track_ids:
        if tid in used_map:
            u = used_map[tid]
            print(f"[USED]     {tid:<18} -> {u.get('project')} ({u.get('title', '')}, {u.get('bpm')} BPM)")
            conflicts += 1
        elif tid in rej_map:
            r = rej_map[tid]
            print(f"[REJECTED] {tid:<18} -> {r.get('reason', 'blacklisted')} ({r.get('title', '')})")
            conflicts += 1
        else:
            print(f"[OK]       {tid:<18} -> available")
    return 1 if (conflicts and args.strict) else 0


def cmd_add(args: argparse.Namespace) -> int:
    data = load_ledger(args.ledger)
    meta = lookup_cuebox(args.track_id)
    entry = {
        "track_id": args.track_id,
        "project": args.project,
        "title": args.title or meta.get("title") or "",
        "artist": args.artist or meta.get("artist") or "",
        "bpm": args.bpm if args.bpm is not None else meta.get("bpm"),
        "genre": args.genre or meta.get("genre") or "",
        "vocal": args.vocal if args.vocal is not None else meta.get("vocal"),
        "clip_duration": args.duration,
        "status": args.status,
        "date": args.date or datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "note": args.note or "",
    }
    used = [x for x in data.get("used", []) if not (x["track_id"] == args.track_id and x["project"] == args.project)]
    used.append(entry)
    data["used"] = used
    save_ledger(args.ledger, data)
    print(f"Recorded {args.track_id} for {args.project} -> {args.ledger}")
    return 0


def cmd_reject(args: argparse.Namespace) -> int:
    data = load_ledger(args.ledger)
    meta = lookup_cuebox(args.track_id)
    entry = {
        "track_id": args.track_id,
        "title": args.title or meta.get("title") or "",
        "artist": meta.get("artist") or "",
        "reason": args.reason,
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    }
    rejected = [x for x in data.get("rejected", []) if x["track_id"] != args.track_id]
    rejected.append(entry)
    data["rejected"] = rejected
    save_ledger(args.ledger, data)
    print(f"Blacklisted {args.track_id} ({args.reason}) -> {args.ledger}")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    data = load_ledger(args.ledger)
    used = data.get("used", [])
    final_used = [u for u in used if u.get("status", "final") == "final"]
    rejected = data.get("rejected", [])

    print(f"Ledger: {args.ledger}")
    print(f"Used tracks: {len(used)} total ({len(final_used)} final deliveries) | Blacklisted: {len(rejected)}")

    buckets: Counter[str] = Counter()
    genres: Counter[str] = Counter()
    vocals: Counter[str] = Counter()
    for u in final_used:
        bpm = u.get("bpm")
        if bpm is None:
            buckets["unknown"] += 1
        elif bpm < 112:
            buckets["slow (<112)"] += 1
        elif bpm < 120:
            buckets["mid (112-119)"] += 1
        elif bpm <= 128:
            buckets["house (120-128)"] += 1
        else:
            buckets["fast (>128)"] += 1
        g = (u.get("genre") or "Unknown").split(",")[0].strip()
        genres[g] += 1
        v = u.get("vocal")
        vocals["vocal" if v is True else ("instrumental" if v is False else "unknown")] += 1

    print("\nFinal-delivery BPM distribution:")
    for k in ["slow (<112)", "mid (112-119)", "house (120-128)", "fast (>128)", "unknown"]:
        if buckets[k]:
            pct = buckets[k] * 100.0 / max(1, len(final_used))
            print(f"  {k:<16}: {buckets[k]:2d} ({pct:5.1f}%)")

    if final_used and buckets["house (120-128)"] / len(final_used) >= 0.75:
        print(
            "\nWARNING: >=75% of final deliveries are clustered in 120-128 BPM. "
            "Consider 95-112 BPM (R&B/Chill/Synthwave) for slow/scenic cuts or 130-145 BPM for high-energy cuts."
        )

    print("\nTop genres (final):")
    for g, c in genres.most_common(8):
        print(f"  {g:<22}: {c}")

    print("\nVocal breakdown (final):", dict(vocals))
    return 0


def build_parser(default_ledger: Path = DEFAULT_LEDGER) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ledger", type=Path, default=default_ledger, help="Path to ledger JSON")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_chk = sub.add_parser("check", help="Check whether track IDs are already used or blacklisted")
    p_chk.add_argument("track_ids", nargs="+")
    p_chk.add_argument("--strict", action="store_true", help="Exit with code 1 if any track is used/rejected")
    p_chk.set_defaults(func=cmd_check)

    p_add = sub.add_parser("add", help="Record a used track for a project")
    p_add.add_argument("track_id")
    p_add.add_argument("--project", required=True)
    p_add.add_argument("--title")
    p_add.add_argument("--artist")
    p_add.add_argument("--bpm", type=float)
    p_add.add_argument("--genre")
    p_add.add_argument("--vocal", type=parse_opt_bool, default=None)
    p_add.add_argument("--duration", type=float, help="Clipped BGM duration in seconds")
    p_add.add_argument("--status", choices=["final", "sfw", "test"], default="final")
    p_add.add_argument("--date")
    p_add.add_argument("--note")
    p_add.set_defaults(func=cmd_add)

    p_rej = sub.add_parser("reject", help="Blacklist a problematic track")
    p_rej.add_argument("track_id")
    p_rej.add_argument("--reason", required=True)
    p_rej.add_argument("--title")
    p_rej.set_defaults(func=cmd_reject)

    p_st = sub.add_parser("stats", help="Show BPM, genre, and vocal distribution across final deliveries")
    p_st.set_defaults(func=cmd_stats)

    return p


def main(argv: Sequence[str] | None = None, *, default_ledger: Path = DEFAULT_LEDGER) -> int:
    args = build_parser(default_ledger=default_ledger).parse_args(argv)
    return int(args.func(args))

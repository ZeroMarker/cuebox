"""CLI entrypoint (`cue`) for cuebox."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from typing import Any

from .models import Track
from .service import CueboxService


def parse_range(spec: str | None) -> tuple[float | None, float | None]:
    if not spec:
        return None, None
    if "-" in spec:
        lo, hi = spec.split("-", 1)
        return (float(lo) if lo else None), (float(hi) if hi else None)
    val = float(spec)
    return val, val


def parse_bool(val: str | None) -> bool | None:
    if val is None:
        return None
    low = val.strip().lower()
    if low in {"true", "1", "yes"}:
        return True
    if low in {"false", "0", "no"}:
        return False
    raise argparse.ArgumentTypeError(f"Expected true/false, got '{val}'")


def print_tracks(tracks: list[Track], as_json: bool) -> None:
    if as_json:
        print(json.dumps([t.to_dict() for t in tracks], indent=2, ensure_ascii=False))
        return
    if not tracks:
        print("No tracks found.")
        return
    for t in tracks:
        dur = f"{t.duration:.1f}s" if t.duration is not None else "?"
        bpm = f"{t.bpm:.0f} BPM" if t.bpm is not None else "-"
        local_mark = " [local]" if t.local_path else ""
        print(f"{t.id:<22} [{t.variant_type:<13}] {dur:>6}  {bpm:>7}  {t.title} — {t.artist}{local_mark}")


def print_obj(obj: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(obj, indent=2, ensure_ascii=False))
        return
    for k, v in obj.items():
        if v is None:
            continue
        if k == "rms_4s_db" and isinstance(v, list):
            compact = " ".join(f"{int(round(x))}" for x in v[:48])
            suffix = f" ... ({len(v)} blocks)" if len(v) > 48 else ""
            print(f"{k}: {compact}{suffix}")
        elif k == "audit_notes" and isinstance(v, list):
            print(f"{k}: {'; '.join(str(x) for x in v)}")
        else:
            print(f"{k}: {v}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cue",
        description="UGC music discovery, variant lineage, and FFmpeg audio cueing CLI.",
    )
    parser.add_argument("--db", type=Path, help="SQLite library path (default: ~/.cuebox/library.db)")
    parser.add_argument("--media-dir", type=Path, help="Media download directory (default: ~/.cuebox/media)")
    parser.add_argument("--json", action="store_true", help="Output structured JSON")

    sub = parser.add_subparsers(dest="command", required=True)

    p_search = sub.add_parser("search", help="Search tracks across providers and local library")
    p_search.add_argument("query", help="Search query")
    p_search.add_argument(
        "--source",
        help="Provider name (audius, openverse, ccmixter, archive, soundcloud, youtube, local)",
    )
    p_search.add_argument("--variant", help="Filter by variant type (cover, remix, slowed_reverb, sped_up, piano, ...)")
    p_search.add_argument("--bpm", help="BPM or BPM range, e.g. 90-130")
    p_search.add_argument("--duration", help="Duration range in seconds, e.g. 30-180")
    p_search.add_argument("--vocals", type=parse_bool, default=None, help="Filter vocals: true or false")
    p_search.add_argument("--limit", type=int, default=10)
    p_search.add_argument("--json", action="store_true", dest="cmd_json")

    p_ver = sub.add_parser("versions", help="Find variants/remixes sharing the same work lineage")
    p_ver.add_argument("track_id", help="Track ID (e.g. audius:... or local:...)")
    p_ver.add_argument("--limit", type=int, default=15)
    p_ver.add_argument("--offline", action="store_true", help="Only query local SQLite lineage store")
    p_ver.add_argument("--json", action="store_true", dest="cmd_json")

    p_rel = sub.add_parser("related", help="Find related tracks")
    p_rel.add_argument("track_id", help="Track ID")
    p_rel.add_argument("--limit", type=int, default=10)
    p_rel.add_argument("--offline", action="store_true", help="Only query local SQLite lineage store")
    p_rel.add_argument("--json", action="store_true", dest="cmd_json")

    p_prev = sub.add_parser("preview", help="Show preview stream URL and metadata")
    p_prev.add_argument("track_id", help="Track ID")
    p_prev.add_argument("--json", action="store_true", dest="cmd_json")

    p_imp = sub.add_parser("import", help="Import one or more remote track IDs or local files/directories into the library")
    p_imp.add_argument("target", nargs="+", help="One or more Track IDs or local file/folder paths")
    p_imp.add_argument("--license", dest="license_note", help="Optional provenance/license note for local files")
    p_imp.add_argument("--no-analyze", action="store_true", help="Skip LUFS/hook analysis during import")
    p_imp.add_argument("--force", action="store_true", help="Re-download remote tracks even when cached audio exists")
    p_imp.add_argument("--json", action="store_true", dest="cmd_json")

    p_ana = sub.add_parser("analyze", help="Analyze duration, LUFS, LRA, true peak, vocals, beat offset, and audit grade")
    p_ana.add_argument("target", nargs="+", help="One or more Track IDs or local audio file paths")
    p_ana.add_argument("--hook-seconds", type=float, default=15.0)
    p_ana.add_argument("--bpm", type=float, default=None, help="Override BPM for beat-phase offset estimation")
    p_ana.add_argument("--json", action="store_true", dest="cmd_json")

    p_clip = sub.add_parser("clip", help="Trim/loop audio with fade-in/out and optional LUFS normalization")
    p_clip.add_argument("target", help="Track ID or local audio file path")
    p_clip.add_argument("-o", "--output", type=Path, required=True, help="Output audio path")
    p_clip.add_argument("--start", type=float, help="Start offset in seconds")
    p_clip.add_argument("--duration", type=float, help="Clip length in seconds")
    p_clip.add_argument("--hook", action="store_true", help="Auto-start at detected high-energy hook window")
    p_clip.add_argument("--fade-in", type=float, default=0.0, help="Fade-in seconds")
    p_clip.add_argument("--fade-out", type=float, default=0.0, help="Fade-out seconds")
    p_clip.add_argument("--loop", action="store_true", help="Loop source audio to fill requested duration")
    p_clip.add_argument("--lufs", type=float, help="Target integrated loudness (e.g. -14)")
    p_clip.add_argument("--align-beat", action="store_true", help="Snap clip start to detected beat onset phase")
    p_clip.add_argument("--bpm", type=float, default=None, help="Override BPM when using --align-beat")
    p_clip.add_argument("--json", action="store_true", dest="cmd_json")

    p_lib = sub.add_parser("library", help="Browse tracks stored in the local SQLite library")
    p_lib.add_argument("--query", default="")
    p_lib.add_argument("--variant")
    p_lib.add_argument("--downloaded", action="store_true", help="Only show tracks with local audio files")
    p_lib.add_argument("--limit", type=int, default=25)
    p_lib.add_argument("--json", action="store_true", dest="cmd_json")

    p_src = sub.add_parser("sources", help="List available music providers/sources")
    p_src.add_argument("--json", action="store_true", dest="cmd_json")

    p_led = sub.add_parser("ledger", help="Project BGM deduplication, blacklist, and BPM stats ledger", add_help=False)
    p_led.add_argument("ledger_args", nargs=argparse.REMAINDER)

    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "ledger":
        from .ledger import main as ledger_main

        return int(ledger_main(raw_argv[1:]))
    parser = build_parser()
    args = parser.parse_args(raw_argv)
    as_json = bool(args.json or getattr(args, "cmd_json", False))
    service = CueboxService(db_path=args.db, media_dir=args.media_dir)

    try:
        if args.command == "search":
            bpm_min, bpm_max = parse_range(args.bpm)
            dur_min, dur_max = parse_range(args.duration)
            tracks = service.search(
                query=args.query,
                source=args.source,
                variant_type=args.variant,
                bpm_min=bpm_min,
                bpm_max=bpm_max,
                duration_min=dur_min,
                duration_max=dur_max,
                vocals=args.vocals,
                limit=args.limit,
            )
            print_tracks(tracks, as_json)
        elif args.command == "versions":
            tracks = service.get_versions(args.track_id, limit=args.limit, fetch_remote=not args.offline)
            print_tracks(tracks, as_json)
        elif args.command == "related":
            tracks = service.get_related(args.track_id, limit=args.limit, fetch_remote=not args.offline)
            print_tracks(tracks, as_json)
        elif args.command == "preview":
            print_obj(service.preview(args.track_id), as_json)
        elif args.command == "import":
            targets = args.target

            def _import_one(t: str) -> list[Track]:
                svc = service if len(targets) == 1 else CueboxService(db_path=args.db, media_dir=args.media_dir)
                target_path = Path(t)
                if target_path.exists():
                    return svc.import_local(target_path, license_note=args.license_note, analyze=not args.no_analyze)
                return [svc.import_track(t, analyze=not args.no_analyze, force=args.force)]

            if len(targets) == 1:
                tracks = _import_one(targets[0])
            else:
                with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
                    batches = list(pool.map(_import_one, targets))
                tracks = [tr for batch in batches for tr in batch]
            print_tracks(tracks, as_json)
        elif args.command == "analyze":
            targets = args.target
            if len(targets) == 1:
                print_obj(service.analyze(targets[0], hook_seconds=args.hook_seconds, bpm=args.bpm), as_json)
            else:
                def _run_one(t: str) -> dict[str, Any]:
                    svc = CueboxService(db_path=args.db, media_dir=args.media_dir)
                    return svc.analyze(t, hook_seconds=args.hook_seconds, bpm=args.bpm)

                with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
                    results = list(pool.map(_run_one, targets))
                if as_json:
                    print(json.dumps(results, indent=2, ensure_ascii=False))
                else:
                    for idx, (t, obj) in enumerate(zip(targets, results)):
                        if idx > 0:
                            print("---")
                        print(f"=== {t} ===")
                        print_obj(obj, False)
        elif args.command == "clip":
            result = service.clip(
                target=args.target,
                output=args.output,
                start=args.start,
                duration=args.duration,
                use_hook=args.hook,
                fade_in=args.fade_in,
                fade_out=args.fade_out,
                loop=args.loop,
                normalize_lufs=args.lufs,
                align_beat=args.align_beat,
                bpm=args.bpm,
            )
            print_obj(result, as_json)
        elif args.command == "library":
            tracks = service.store.search_local(
                query=args.query,
                variant_type=args.variant,
                downloaded_only=args.downloaded,
                limit=args.limit,
            )
            print_tracks(tracks, as_json)
        elif args.command == "sources":
            sources = service.list_sources()
            if as_json:
                print(json.dumps(sources, indent=2, ensure_ascii=False))
            else:
                for src in sources:
                    status = "available" if src["available"] else "unavailable"
                    print(f"{src['name']:<12} [{src['type']:<6}] {status}")
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

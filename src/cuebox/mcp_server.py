"""Zero-dependency MCP JSON-RPC 2.0 stdio server (`cue-mcp`) for AI video editing agents."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from . import __version__
from .service import CueboxService

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "music_search",
        "description": "Search UGC & CC music across providers (audius, openverse, ccmixter, archive, soundcloud, youtube, local) with variant/BPM/duration filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query (song title, mood, genre, or variant keyword)"},
                "source": {"type": "string", "description": "Optional provider name: audius, openverse, ccmixter, archive, soundcloud, youtube, or local"},
                "variant_type": {"type": "string", "description": "Optional variant filter: original, cover, remix, slowed_reverb, sped_up, piano, orchestral, instrumental"},
                "bpm_min": {"type": "number"},
                "bpm_max": {"type": "number"},
                "duration_min": {"type": "number"},
                "duration_max": {"type": "number"},
                "vocals": {"type": "boolean"},
                "limit": {"type": "integer", "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "music_versions",
        "description": "Find all known variants (covers, remixes, slowed/sped-up, instrumental) of the same musical work.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "track_id": {"type": "string", "description": "Track ID such as audius:<id> or local:<id>"},
                "limit": {"type": "integer", "default": 15},
                "fetch_remote": {"type": "boolean", "default": True},
            },
            "required": ["track_id"],
        },
    },
    {
        "name": "music_related",
        "description": "Discover related tracks by mood, tags, or platform relations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "track_id": {"type": "string"},
                "limit": {"type": "integer", "default": 10},
                "fetch_remote": {"type": "boolean", "default": True},
            },
            "required": ["track_id"],
        },
    },
    {
        "name": "music_preview",
        "description": "Return preview stream URL, page URL, and metadata for a track.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "track_id": {"type": "string"},
            },
            "required": ["track_id"],
        },
    },
    {
        "name": "music_import",
        "description": "Import a remote track ID (downloads audio) or local file/directory into the SQLite library.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Track ID or local file/directory path"},
                "license_note": {"type": "string"},
                "analyze": {"type": "boolean", "default": True},
            },
            "required": ["target"],
        },
    },
    {
        "name": "music_analyze",
        "description": "Analyze duration, integrated LUFS, true peak dBFS, and highest-energy hook window of a track or file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Imported track ID or local audio file path"},
                "hook_seconds": {"type": "number", "default": 15.0},
            },
            "required": ["target"],
        },
    },
    {
        "name": "music_clip",
        "description": "Clip/loop an audio track with FFmpeg, supporting hook-window start, fades, and LUFS normalization.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Track ID or local audio file path"},
                "output": {"type": "string", "description": "Output audio file path"},
                "start": {"type": "number", "description": "Start time in seconds"},
                "duration": {"type": "number", "description": "Output duration in seconds"},
                "use_hook": {"type": "boolean", "default": False, "description": "Auto-start at detected hook window"},
                "fade_in": {"type": "number", "default": 0.0},
                "fade_out": {"type": "number", "default": 0.0},
                "loop": {"type": "boolean", "default": False},
                "normalize_lufs": {"type": "number", "description": "Target LUFS loudness, e.g. -14"},
            },
            "required": ["target", "output"],
        },
    },
    {
        "name": "music_sources",
        "description": "List all registered music providers and whether each is currently available.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


def dispatch_tool(service: CueboxService, name: str, args: dict[str, Any]) -> Any:
    if name == "music_search":
        tracks = service.search(
            query=args["query"],
            source=args.get("source"),
            variant_type=args.get("variant_type"),
            bpm_min=args.get("bpm_min"),
            bpm_max=args.get("bpm_max"),
            duration_min=args.get("duration_min"),
            duration_max=args.get("duration_max"),
            vocals=args.get("vocals"),
            limit=int(args.get("limit", 10)),
        )
        return [t.to_dict() for t in tracks]
    if name == "music_versions":
        tracks = service.get_versions(
            track_id=args["track_id"],
            limit=int(args.get("limit", 15)),
            fetch_remote=bool(args.get("fetch_remote", True)),
        )
        return [t.to_dict() for t in tracks]
    if name == "music_related":
        tracks = service.get_related(
            track_id=args["track_id"],
            limit=int(args.get("limit", 10)),
            fetch_remote=bool(args.get("fetch_remote", True)),
        )
        return [t.to_dict() for t in tracks]
    if name == "music_preview":
        return service.preview(args["track_id"])
    if name == "music_import":
        target = args["target"]
        analyze = bool(args.get("analyze", True))
        if Path(target).exists():
            tracks = service.import_local(target, license_note=args.get("license_note"), analyze=analyze)
            return [t.to_dict() for t in tracks]
        return service.import_track(target, analyze=analyze).to_dict()
    if name == "music_analyze":
        return service.analyze(args["target"], hook_seconds=float(args.get("hook_seconds", 15.0)))
    if name == "music_clip":
        return service.clip(
            target=args["target"],
            output=args["output"],
            start=args.get("start"),
            duration=args.get("duration"),
            use_hook=bool(args.get("use_hook", False)),
            fade_in=float(args.get("fade_in", 0.0)),
            fade_out=float(args.get("fade_out", 0.0)),
            loop=bool(args.get("loop", False)),
            normalize_lufs=args.get("normalize_lufs"),
        )
    if name == "music_sources":
        return service.list_sources()
    raise ValueError(f"Unknown tool: {name}")


def handle_request(service: CueboxService, msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "cuebox", "version": __version__},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            payload = dispatch_tool(service, tool_name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"error: {exc}"}],
                    "isError": True,
                },
            }
    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cue-mcp", description="cuebox MCP stdio server")
    parser.add_argument("--db", type=Path, help="SQLite library path")
    parser.add_argument("--media-dir", type=Path, help="Media download directory")
    args = parser.parse_args(argv)
    service = CueboxService(db_path=args.db, media_dir=args.media_dir)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue
        response = handle_request(service, msg)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

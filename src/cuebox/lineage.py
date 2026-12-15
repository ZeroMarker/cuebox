"""Variant classification and canonical work-title normalization for music lineage."""

from __future__ import annotations

import hashlib
import re

# Ordered from most specific to most general
VARIANT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("slowed_reverb", re.compile(r"\b(slowed\s*[\+&]\s*reverb|slowed\s+down|slowed|reverb\s+version)\b", re.I)),
    ("sped_up", re.compile(r"\b(sped\s*up|speed\s*up|nightcore|1\.\d+x)\b", re.I)),
    (
        "piano",
        re.compile(
            r"(?:[\(\[\{][^)\]\}]*\bpiano\b[^)\]\}]*[\)\]\}]"
            r"|\bpiano\s+(?:cover|version|solo|arrangement|remix|instrumental|edit|mix)\b"
            r"|\b(?:cover|version|solo|arrangement|remix|instrumental)\s*[-–—(]?\s*piano\b"
            r"|[-–—|]\s*piano\s*$)",
            re.I,
        ),
    ),
    ("orchestral", re.compile(r"\b(orchestral|symphonic|cinematic\s*(version|arrangement|cover)|strings\s*version)\b", re.I)),
    ("instrumental", re.compile(r"\b(instrumental|karaoke|no\s*vocals|backing\s*track|off\s*vocal)\b", re.I)),
    ("phonk", re.compile(r"\b(phonk|drift\s*phonk)\b", re.I)),
    ("lofi", re.compile(r"\b(lo[\-\s]?fi|chillhop)\b", re.I)),
    ("mashup", re.compile(r"\b(mashup|mash[\-\s]?up)\b", re.I)),
    (
        "remix",
        re.compile(
            r"\b(remix|re-mix|bootleg|flip|edit|vip|rework"
            r"|club\s+mix|dance\s+mix|extended\s+mix|radio\s+mix|dj\s+mix)\b",
            re.I,
        ),
    ),
    (
        "cover",
        re.compile(
            r"(?:[\(\[\{][^)\]\}]*\b(?:cover|acoustic|live\s*version|arrangement|guitar\s*version|violin\s*version)\b[^)\]\}]*[\)\]\}]"
            r"|\b(?:cover|acoustic|live)\s+(?:version|cover|by|of|arrangement)\b"
            r"|\b(?:piano|acoustic|guitar|violin|orchestral|vocal)\s+cover\b"
            r"|[-–—|]\s*(?:cover|acoustic|live\s*version|arrangement|guitar\s*version|violin\s*version)\b)",
            re.I,
        ),
    ),
]

NON_VOCAL_VARIANTS = {"instrumental", "piano", "orchestral"}

# Strip parenthetical/bracketed variant descriptors and trailing "- Remix" tags to find the canonical work title
BRACKET_STRIP_RE = re.compile(
    r"[\(\[\{][^)\]\}]*("
    r"remix|cover|slowed|reverb|sped\s*up|speed\s*up|nightcore|piano|orchestral|"
    r"instrumental|karaoke|acoustic|live|edit|flip|bootleg|vip|mashup|version|"
    r"lofi|lo-fi|phonk|official|audio|video|hq|hd|extended|short|radio|"
    r"feat\.?|featuring|ft\.?"
    r")[^)\]\}]*[\)\]\}]",
    re.I,
)
TRAILING_TAG_RE = re.compile(
    r"\s*[-–—|]\s*.*("
    r"remix|cover|slowed|reverb|sped\s*up|nightcore|piano|orchestral|"
    r"instrumental|acoustic|edit|flip|bootleg|mashup|version|lofi|lo-fi|phonk"
    r").*$",
    re.I,
)
WHITESPACE_RE = re.compile(r"\s+")
PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)


def classify_variant(title: str, tags: list[str] | None = None, is_remix: bool = False) -> tuple[str, bool | None]:
    """Infer variant_type and optional vocals flag from title/tags."""
    haystack = title if not tags else f"{title} {' '.join(tags)}"
    for variant, pattern in VARIANT_PATTERNS:
        if pattern.search(haystack):
            vocals = False if variant in NON_VOCAL_VARIANTS else None
            return variant, vocals
    if is_remix:
        return "remix", None
    return "original", None


def canonicalize_title(title: str) -> str:
    """Normalize a track title into its canonical base work title."""
    cleaned = BRACKET_STRIP_RE.sub(" ", title)
    cleaned = TRAILING_TAG_RE.sub(" ", cleaned)
    cleaned = PUNCT_RE.sub(" ", cleaned)
    cleaned = WHITESPACE_RE.sub(" ", cleaned).strip().lower()
    return cleaned or title.strip().lower()


def make_work_id(title: str) -> tuple[str, str]:
    """Return (work_id, canonical_title) for grouping cross-platform variants."""
    canonical = canonicalize_title(title)
    digest = hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:12]
    return f"work_{digest}", canonical

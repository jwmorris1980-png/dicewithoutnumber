"""Small, deterministic helpers for the Discord character journal."""

from __future__ import annotations

import re


def clean_character_name(value: str) -> str:
    """Return a safe, human-readable character name or an empty string."""
    value = re.sub(r"\s+", " ", (value or "").strip())
    value = value.strip(" .,:;!?-_")
    if not 2 <= len(value) <= 60 or not re.fullmatch(r"[\wÀ-ÿ][\wÀ-ÿ '‘’.-]*", value):
        return ""
    return value


def extract_introduced_name(content: str) -> str:
    """Recognize only deliberate in-character introductions, never guesses."""
    match = re.search(
        r"\b(?:my\s+character(?:'s)?\s+name\s+is|i(?:'m|\s+am)\s+playing)\s+"
        r"([\wÀ-ÿ][\wÀ-ÿ '‘’.-]{1,59})(?:[.!?]|$)",
        content or "",
        flags=re.IGNORECASE,
    )
    return clean_character_name(match.group(1)) if match else ""


def portrait_prompt(name: str, appearance: str = "") -> str:
    detail = appearance.strip() or "an original tabletop roleplaying character"
    return (
        f"character portrait of {name}, {detail}, cinematic tabletop RPG illustration, "
        "head and shoulders, expressive face, detailed fantasy or science-fiction attire, "
        "no words, no letters, no watermark"
    )


def summarize_events(name: str, events: list[str]) -> str:
    """Make a concise, factual recap without inventing actions or requiring an AI key."""
    fragments = []
    for event in events[-6:]:
        text = " ".join((event or "").split())
        if not text or text.startswith("!"):
            continue
        sentence = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0].strip()
        if sentence:
            fragments.append(sentence[:180])
    if not fragments:
        return f"{name}'s story has not recorded any actions yet."
    joined = " • ".join(fragments[-3:])
    return f"Recent deeds: {joined}"[:1000]

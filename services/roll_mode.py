"""Normal / advantage / disadvantage handling for single-d20 rolls."""
import re

MODES = ("normal", "advantage", "disadvantage")
_KEEP = {"advantage": "kh1", "disadvantage": "kl1"}
_KEYWORDS = {
    "adv": "advantage", "advantage": "advantage",
    "dis": "disadvantage", "disadv": "disadvantage", "disadvantage": "disadvantage",
}
_KEYWORD_RE = re.compile(r"(?<![\w-])(adv|advantage|dis|disadv|disadvantage)(?![\w-])", re.IGNORECASE)
# A single d20 at the start of a roll (after an optional "3x " repeat), not already kept/dropped.
_D20_RE = re.compile(r"^(\s*(?:\d+\s*[x#]\s*)?)1?d20(?![\d]|k|d)", re.IGNORECASE)


def extract_mode(expression):
    """Pull an adv/dis keyword out of a typed roll. Returns (expression, mode)."""
    found = _KEYWORD_RE.search(expression or "")
    if not found:
        return expression, "normal"
    cleaned = (expression[:found.start()] + expression[found.end():]).strip()
    return re.sub(r"\s{2,}", " ", cleaned), _KEYWORDS[found.group(1).lower()]


def apply_mode(expression, mode):
    """Turn the leading 1d20 of each comma-separated roll into 2d20kh1 / 2d20kl1."""
    keep = _KEEP.get(mode)
    if not keep or not expression:
        return expression
    parts = expression.split(",")
    parts = [_D20_RE.sub(lambda m: f"{m.group(1)}2d20{keep}", part, count=1) for part in parts]
    return ",".join(parts)


def mode_label(mode):
    return {"advantage": "Advantage", "disadvantage": "Disadvantage"}.get(mode, "")

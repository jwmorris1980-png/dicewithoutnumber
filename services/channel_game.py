"""Persistent channel rules context; no model calls or global game state."""
import re

GAMES = {
    "dnd-4e-phb": ("D&D 4e", 20, "Dexterity modifier + half your level (rounded down) + other initiative bonuses"),
    "swn": ("Stars Without Number Revised", 8, "Dexterity modifier + any initiative bonuses"),
    "pathfinder1e": ("Pathfinder 1e", 20, "Dexterity modifier + any initiative bonuses"),
    "pathfinder2e": ("Pathfinder 2e", 20, "your total Perception modifier, or a GM-approved skill modifier"),
}
SELECTORS = "`/dnd4e`, `/swn`, `/pathfinder1e`, or `/pathfinder2e`"


def scope_for(target):
    guild = getattr(target, "guild_id", None) or getattr(getattr(target, "guild", None), "id", None)
    channel = getattr(target, "channel_id", None) or getattr(getattr(target, "channel", None), "id", None)
    return f"rules-channel:{guild or 'dm'}:{channel}" if channel else None


def selected_game(db, target):
    scope = scope_for(target)
    return db.get_setting(scope, "rules_pack") if scope and db else None


def initiative_expression(pack, modifier=0):
    if pack not in GAMES:
        raise ValueError(f"Choose this channel's game first with {SELECTORS}.")
    title, sides, guidance = GAMES[pack]
    return f"1d{sides}{modifier:+d}", f"{title} initiative; total modifier {modifier:+d}"


def initiative_help(pack):
    title, sides, guidance = GAMES[pack]
    return (f"**{title} initiative:** roll 1d{sides} plus {guidance}. "
            "Highest result acts first; the GM resolves ties and special abilities. "
            "Use `/initiative modifier:5` with your total modifier (replace 5). "
            "Without a modifier it rolls with +0; character bonuses are not added automatically.")


def initiative_request(expression):
    match = re.fullmatch(r"(?:roll\s+)?(?:initiative|init)(?:\s*([+-]?\d+))?", expression.strip(), re.I)
    return int(match[1] or 0) if match else None

"""Convert Characters Without Number exports without altering generic imports."""
import copy


ATTRIBUTES = dict(str="strength", dex="dexterity", con="constitution",
                  int="intelligence", wis="wisdom", cha="charisma")


def modifier(score):
    score = int(score)
    return -2 if score <= 3 else -1 if score <= 7 else 0 if score <= 13 else 1 if score <= 17 else 2


def convert_charwn(data):
    flags = data.get("flags", {})
    exported = flags.get("characters-without-number", {}) if isinstance(flags, dict) else {}
    raw = exported.get("character") if isinstance(exported, dict) else None
    foundry = isinstance(raw, dict)
    raw = raw if foundry else data
    if not isinstance(raw.get("gameSystem"), str) or not isinstance(raw.get("attributes"), dict):
        return data
    result = copy.deepcopy(raw)
    result.pop("gameSystem", None)  # Normalization may run again when saving.
    result["system"] = raw["gameSystem"].upper()
    result["class"] = raw.get("classId", "Hero")
    result["hp"] = raw.get("hitPointsCurrent", raw.get("hitPointsMax", 0))
    result["ac"] = raw.get("armorClass", 10)
    result["attributes"] = {name: modifier(value) for name, value in raw["attributes"].items()}
    result["skills"] = {s["skillId"]: int(s["rank"]) for s in raw.get("skills", [])
                        if isinstance(s, dict) and "skillId" in s and "rank" in s}
    result["saves"] = raw.get("savingThrows", {})
    result["weapons"] = []
    result["import_note"] = "Re-export and import again after changing your character on Characters Without Number."
    if not foundry:
        result["import_note"] += " For weapon buttons, use Export > Foundry VTT .json (includes weapon details)."
        return result
    for item in data.get("items", []):
        if not isinstance(item, dict) or item.get("type") != "weapon":
            continue
        weapon = item.get("system", {})
        if weapon.get("location") != "readied":
            continue
        stats = [result["attributes"].get(ATTRIBUTES.get(weapon.get(key), weapon.get(key)))
                 for key in ("stat", "secondStat")]
        stats = [value for value in stats if value is not None]
        if not stats or not weapon.get("skill") or "ab" not in weapon or "attackBonus" not in raw:
            continue
        attr = max(stats)
        rank = result["skills"].get(weapon["skill"].lower(), -1)
        attack = int(raw["attackBonus"]) + int(weapon["ab"]) + attr + (rank if rank >= 0 else -2)
        damage_bonus = attr + (max(rank, 0) if weapon.get("skillBoostsDamage") else 0)
        result["weapons"].append({"name": item["name"], "to_hit": attack,
                                  "damage": f"{weapon['damage']}{damage_bonus:+d}" if weapon.get("damage") else None})
    result["import_note"] += " Weapon rolls use exported base stats; apply situational and focus bonuses separately."
    return result

import csv
import io
from types import SimpleNamespace

from cogs.sheets import CharacterSheetCog


def test_swn_labeled_sheet_imports_iron_knight_layout():
    rows = [
        ["Stars Without Number - Character Sheet", "Yellow Shard"],
        ["", "Level", "", "3"],
        [],
        ["", "Strength", "", "", "", "", "12", "", "", "+0"],
        ["", "Dexterity", "", "", "", "", "8", "", "", "+0"],
        ["", "Constitution", "", "", "", "", "12", "", "", "+0"],
        ["", "Intelligence", "", "", "", "", "15", "", "", "+1"],
        ["", "Wisdom", "", "", "", "", "18", "", "", "+2"],
        ["", "Charisma", "", "", "", "", "7", "", "", "-1"],
        ["", "AC", "", "10"],
        ["", "", "", "", "", "", "", "", "Skills", "", "", "", "", "", "", "", "2"],
        ["", "", "", "", "", "", "", "", "Sunblade", "", "", "", "", "", "", "", "2"],
        ["", "", "", "", "", "", "", "", "Fix", "", "", "", "", "", "", "", "0"],
    ]
    output = io.StringIO()
    csv.writer(output).writerows(rows)

    character, error = CharacterSheetCog(SimpleNamespace(db=None)).parse_awn_google_sheet(output.getvalue())

    assert error is None
    assert character["name"] == "Yellow Shard"
    assert character["system"] == "SWN"
    assert character["level"] == 3
    assert character["attributes"] == {
        "strength": 12, "dexterity": 8, "constitution": 12,
        "intelligence": 15, "wisdom": 18, "charisma": 7,
    }
    assert character["skills"] == {"sunblade": 2, "fix": 0}


def test_labeled_sheet_imports_vertical_fields_and_skill_aliases():
    rows = [
        ["Custom Character Sheet"],
        ["Character Name"],
        ["Uplifted Porg"],
        ["Role"],
        ["Hacker"],
        ["Hit Points"],
        ["12"],
        ["Defense"],
        ["14"],
        ["Strength", "+1"],
        ["Dexterity", "+2"],
        ["Trained Skills"],
        ["Program", "+1"],
        ["Sneak", "0"],
    ]

    character, error = CharacterSheetCog(SimpleNamespace(db=None)).parse_labeled_google_sheet(rows)

    assert error is None
    assert character["name"] == "Uplifted Porg"
    assert character["class"] == "Hacker"
    assert character["hp"] == 12
    assert character["ac"] == 14
    assert character["attributes"] == {
        "strength": 1, "dexterity": 2, "constitution": 0,
        "intelligence": 0, "wisdom": 0, "charisma": 0,
    }
    assert character["skills"] == {"program": 1, "sneak": 0}

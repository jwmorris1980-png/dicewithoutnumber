from types import SimpleNamespace

from cogs.sheets import CharacterSheetCog


def test_labeled_swn_import_stops_before_the_foci_section():
    rows = [
        ["Stars Without Number Character Sheet"],
        ["Name", "Admiral Fon"],
        ["Level", "3"],
        ["Strength", "10"],
        ["Dexterity", "8"],
        ["Constitution", "10"],
        ["Intelligence", "12"],
        ["Wisdom", "14"],
        ["Charisma", "14"],
        ["Skills"],
        ["Fix", "1"],
        ["Know", "0"],
        ["Foci"],
        ["Ghost Tech", "2"],
        ["Specialist", "1"],
        ["Armsman", "1"],
    ]

    character, error = CharacterSheetCog(SimpleNamespace()).parse_labeled_google_sheet(rows)

    assert error is None
    assert character["skills"] == {"fix": 1, "know": 0}

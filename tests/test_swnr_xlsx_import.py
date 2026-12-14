import io
from types import SimpleNamespace

from openpyxl import Workbook

from cogs.sheets import CharacterSheetCog


def test_swnr_xlsx_import_preserves_merged_cell_character_values():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Character Sheet"
    sheet.cell(2, 2, "Name")
    sheet.cell(2, 3, "Admiral Fon")
    sheet.cell(2, 8, "Level")
    sheet.cell(2, 9, 3)
    sheet.cell(3, 3, "Warrior")
    sheet.cell(6, 8, "Skills")
    sheet.cell(7, 8, "Administer")
    sheet.cell(7, 10, -1)
    sheet.cell(8, 8, "Fix")
    sheet.cell(8, 10, 1)
    sheet.cell(9, 8, "Foci")
    sheet.cell(9, 10, 2)
    for row, (name, score) in enumerate((
        ("Strength", 10), ("Dexterity", 8), ("Constitution", 10),
        ("Intelligence", 12), ("Wisdom", 14), ("Charisma", 14),
    ), start=20):
        sheet.cell(row, 2, name)
        sheet.cell(row, 4, score)
    sheet.cell(12, 6, 1)
    sheet.cell(14, 3, 5)
    sheet.cell(14, 6, 13)

    output = io.BytesIO()
    workbook.save(output)
    character, error = CharacterSheetCog(SimpleNamespace(db=None)).parse_google_sheet_xlsx(output.getvalue())

    assert error is None
    assert character["name"] == "Admiral Fon"
    assert character["level"] == 3
    assert character["hp"] == 5
    assert character["ac"] == 13
    assert character["skills"] == {"administer": -1, "fix": 1}


def test_alternate_swn_xlsx_import_reads_combat_stats_and_skill_levels():
    rows = [["" for _ in range(33)] for _ in range(45)]
    rows[1][1], rows[1][3] = "Name", "Evgeny Chernov"
    rows[2][1], rows[2][3], rows[2][29], rows[2][32] = "Background", "Crafter", "Current HP", 12
    rows[3][1], rows[3][2] = "Level", 1
    rows[4][29], rows[4][32] = "Attack Bonus", 0
    rows[5][29], rows[5][32] = "Armor Class", 11
    for row, (name, score) in enumerate((("strength", 14), ("dexterity", 16), ("constitution", 9), ("intelligence", 14), ("wisdom", 9), ("charisma", 11)), start=8):
        rows[row][8], rows[row][10] = name.title(), score
    rows[16][8], rows[16][11] = "Administer", -1
    rows[17][8], rows[17][11] = "Fix", 3

    character, error = CharacterSheetCog(SimpleNamespace(db=None)).parse_swn_alternate_google_sheet(rows)

    assert error is None
    assert character["name"] == "Evgeny Chernov"
    assert (character["hp"], character["ac"], character["skills"]) == (12, 11, {"fix": 3})


def test_native_cwn_xlsx_import_reads_character_tab_values():
    rows = [["" for _ in range(51)] for _ in range(48)]
    rows[0][0] = "Cities Without Number Character Sheet"
    rows[3][1], rows[5][3], rows[5][16] = "Annie Wesley Hardin", 1, "Outlander"
    rows[4][27], rows[7][50], rows[14][50] = 3, 11, 0
    for row, (name, score) in enumerate((("strength", 10), ("dexterity", 14), ("constitution", 11), ("intelligence", 9), ("wisdom", 7), ("charisma", 13)), start=8):
        rows[row][1], rows[row][6] = name.title(), score
    rows[17][1], rows[17][7] = "Administer", -1
    rows[18][1], rows[18][7] = "Perform", 1

    character, error = CharacterSheetCog(SimpleNamespace(db=None)).parse_cwn_native_google_sheet(rows)

    assert error is None
    assert character["name"] == "Annie Wesley Hardin"
    assert character["system"] == "CWN"
    assert (character["hp"], character["ac"], character["skills"]) == (3, 11, {"perform": 1})

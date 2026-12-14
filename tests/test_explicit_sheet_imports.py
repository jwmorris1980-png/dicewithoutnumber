import asyncio
from types import SimpleNamespace

from bot import WithoutNumberBot
from cogs.sheets import CharacterSheetCog


def test_sheet_drops_are_not_auto_imported():
    assert asyncio.run(WithoutNumberBot._handle_character_sheet_drop(SimpleNamespace(), SimpleNamespace())) is False


def test_import_is_a_first_class_sheet_command():
    assert CharacterSheetCog.import_slash.name == "import"
    assert "import" in CharacterSheetCog.importsheet_prefix.aliases

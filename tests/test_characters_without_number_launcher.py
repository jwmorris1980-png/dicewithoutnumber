from types import SimpleNamespace

from cogs.sheets import CharacterSheetCog, CharactersWithoutNumberView


def test_character_builder_launcher_has_each_supported_system():
    view = CharactersWithoutNumberView()

    assert [button.url for button in view.children] == [
        "https://characterswithoutnumber.app/swn-character-builder/",
        "https://characterswithoutnumber.app/cwn-character-builder/",
        "https://characterswithoutnumber.app/wwn-character-builder/",
    ]


def test_character_builder_launcher_explains_json_handoff():
    embed = CharacterSheetCog(SimpleNamespace())._characters_without_number_embed()

    assert "Export JSON" in embed.description
    assert "/importjson" in embed.description

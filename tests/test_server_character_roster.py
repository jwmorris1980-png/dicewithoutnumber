from services.database import DatabaseService


def test_server_registry_keeps_multiple_characters_for_one_player(tmp_path):
    db = DatabaseService(str(tmp_path / "bot.db"))
    db.save_character(12, "Pavel", "AWN", {"name": "Pavel"})
    db.save_character(12, "Mara", "AWN", {"name": "Mara"})

    db.register_server_character(34, 12, "Pavel")
    db.register_server_character(34, 12, "Mara")

    roster = db.list_server_characters(34)
    assert sorted(character["name"] for character in roster) == ["Mara", "Pavel"]


def test_startup_backfills_previously_hidden_characters_into_existing_server_roster(tmp_path):
    path = tmp_path / "bot.db"
    db = DatabaseService(str(path))
    db.save_character(12, "Pavel", "AWN", {"name": "Pavel"})
    db.save_character(12, "Mara", "AWN", {"name": "Mara"})
    db.register_server_character(34, 12, "Pavel")

    restored_db = DatabaseService(str(path))

    roster = restored_db.list_server_characters(34)
    assert sorted(character["name"] for character in roster) == ["Mara", "Pavel"]


def test_renaming_character_retains_channel_and_server_references(tmp_path):
    db = DatabaseService(str(tmp_path / "bot.db"))
    db.save_character(12, "Level", "SWN", {"name": "Level"})
    db.bind_character(12, 56, "channel", "Level")
    db.register_server_character(34, 12, "Level")

    assert db.rename_character(12, "Level", "Admiral Fon")
    assert db.get_character(12, "Level") is None
    assert db.get_character(12, "Admiral Fon")["name"] == "Admiral Fon"
    assert db.get_binding(12, 56, "channel") == "Admiral Fon"
    assert [character["name"] for character in db.list_server_characters(34)] == ["Admiral Fon"]


def test_linked_sheet_characters_are_available_for_background_refresh(tmp_path):
    db = DatabaseService(str(tmp_path / "bot.db"))
    url = "https://docs.google.com/spreadsheets/d/sheet-id/edit"
    db.save_character(12, "Pavel", "SWN", {"name": "Pavel"}, url)

    linked = db.list_linked_sheet_characters()

    assert len(linked) == 1
    assert linked[0]["user_id"] == "12"
    assert linked[0]["name"] == "Pavel"
    assert linked[0]["source_url"] == url

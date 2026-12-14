import asyncio
from types import SimpleNamespace

from services.character_journal_service import (
    clean_character_name,
    extract_introduced_name,
    portrait_prompt,
    summarize_events,
)
from services.database import DatabaseService
from cogs.character_journal import CharacterLookupCog


def test_explicit_character_name_is_cleaned_and_rejects_invalid_input():
    assert clean_character_name("  Nyx O'Rourke  ") == "Nyx O'Rourke"
    assert clean_character_name("x") == ""
    assert clean_character_name("Nyx @everyone") == ""


def test_clear_introduction_discovers_a_character_name_without_guessing():
    assert extract_introduced_name("My character's name is Mn‘Taru Ma‘juii.") == "Mn‘Taru Ma‘juii"
    assert extract_introduced_name("Nyx enters the tavern.") == ""


def test_journal_summary_is_short_and_uses_only_recorded_events():
    summary = summarize_events("Nyx", ["Nyx opens the sealed vault.", "She rescues the courier!"])
    assert summary == "Recent deeds: Nyx opens the sealed vault. • She rescues the courier!"
    assert "Nyx" in portrait_prompt("Nyx", "silver-haired pilot")


def test_journal_events_are_isolated_by_channel_and_player(tmp_path):
    db = DatabaseService(str(tmp_path / "journal.db"))
    db.save_character_journal(1, 2, 3, "Nyx", "pilot")
    assert db.get_character_journal(1, 2, 3)["character_name"] == "Nyx"
    assert db.add_character_journal_event(1, 2, 3, "Nyx opens the vault.") == 1
    assert db.get_character_journal_events(1, 2, 3) == ["Nyx opens the vault."]
    assert db.get_character_journal(1, 9, 3) is None


def test_history_message_id_prevents_duplicate_backfill_events(tmp_path):
    db = DatabaseService(str(tmp_path / "journal.db"))
    db.save_character_journal(1, 2, 3, "Winny")
    assert db.add_character_journal_event(1, 2, 3, "Winny waits by the door.", 44) == 1
    assert db.add_character_journal_event(1, 2, 3, "Winny waits by the door.", 44) == 1
    assert db.get_character_journal(1, 2, 3)["event_count"] == 1


def test_short_lookup_prefers_an_exact_character_name():
    journals = [{"character_name": "Winny"}, {"character_name": "Winny the Porg"}]
    assert CharacterLookupCog._match(journals, "winny")["character_name"] == "Winny"


def test_short_lookup_backfills_once_when_a_character_is_not_indexed():
    class Database:
        journals = []

        def list_server_character_journals(self, *_):
            return self.journals

    class JournalCog:
        async def _backfill_channel(self, _channel):
            db.journals.append({"character_name": "Winny"})

    db = Database()
    bot = SimpleNamespace(db=db, get_cog=lambda name: JournalCog() if name == "CharacterJournalCog" else None)
    lookup = CharacterLookupCog(bot)
    assert asyncio.run(lookup._find_or_backfill(1, SimpleNamespace(id=2), "Winny"))["character_name"] == "Winny"


def test_short_lookup_finds_a_character_indexed_in_another_channel(tmp_path):
    db = DatabaseService(str(tmp_path / "journal.db"))
    db.save_character_journal(1, 99, 3, "Winny")
    lookup = CharacterLookupCog(SimpleNamespace(db=db, get_cog=lambda _: None))
    assert lookup._find(1, "winny")["channel_id"] == "99"

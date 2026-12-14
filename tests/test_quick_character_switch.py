import asyncio
from types import SimpleNamespace

from cogs.sheets import CharacterSheetCog


class FakeDatabase:
    def __init__(self):
        self.bindings = []
        self.registrations = []

    def get_user_characters(self, _user_id):
        return ["Austin Krow", "Unknown Operator"]

    def bind_character(self, user_id, target_id, target_type, name):
        self.bindings.append((user_id, target_id, target_type, name))

    def register_server_character(self, guild_id, user_id, name):
        self.registrations.append((guild_id, user_id, name))


def make_message(content):
    sent = []

    async def send(text):
        sent.append(text)

    return SimpleNamespace(
        content=content,
        author=SimpleNamespace(id=12),
        channel=SimpleNamespace(id=34, category_id=56, send=send),
        guild=SimpleNamespace(id=78),
        sent=sent,
    )


def test_exact_character_name_switches_case_insensitively_in_current_channel():
    db = FakeDatabase()
    cog = CharacterSheetCog(SimpleNamespace(db=db, get_command=lambda _name: None))
    message = make_message("!austin krow")

    handled = asyncio.run(cog.handle_quick_character_switch(message))

    assert handled
    assert db.bindings == [(12, 34, "channel", "Austin Krow")]
    assert message.sent[0].endswith("for this channel.")


def test_unknown_name_is_not_interpreted_as_character_switch():
    db = FakeDatabase()
    cog = CharacterSheetCog(SimpleNamespace(db=db, get_command=lambda _name: None))

    assert not asyncio.run(cog.handle_quick_character_switch(make_message("!not a character")))
    assert db.bindings == []


def test_real_command_takes_priority_over_character_name():
    db = FakeDatabase()
    cog = CharacterSheetCog(SimpleNamespace(db=db, get_command=lambda name: object() if name == "roll" else None))

    assert not asyncio.run(cog.handle_quick_character_switch(make_message("!roll 1d20")))
    assert db.bindings == []

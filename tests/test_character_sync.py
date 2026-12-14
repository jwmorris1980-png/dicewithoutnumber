import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.sheets import CharacterSheetCog


class FakeDatabase:
    def __init__(self):
        self.saved = {
            "Misho Iashvili": {
                "name": "Misho Iashvili",
                "source_url": None,
            }
        }

    def get_character(self, _user_id, name):
        return self.saved.get(name)

    def get_user_characters(self, _user_id):
        return list(self.saved)


class FakeResponse:
    def __init__(self):
        self.deferred = False

    def is_done(self):
        return self.deferred

    async def defer(self, **_kwargs):
        self.deferred = True


class FakeInteraction:
    def __init__(self):
        self.user = SimpleNamespace(id=12)
        self.response = FakeResponse()
        self.followup = SimpleNamespace(send=AsyncMock())


def test_update_slash_uses_shared_sync_implementation():
    cog = CharacterSheetCog(SimpleNamespace(db=FakeDatabase()))
    cog._perform_sync = AsyncMock()
    interaction = FakeInteraction()

    with patch("cogs.sheets.discord.Interaction", FakeInteraction):
        asyncio.run(cog.update_slash.callback(cog, interaction, "Misho Iashvili", "https://example.test/sheet"))

    cog._perform_sync.assert_awaited_once_with(
        interaction, "Misho Iashvili", "https://example.test/sheet"
    )


def test_sync_without_saved_url_explains_how_to_link_existing_character():
    cog = CharacterSheetCog(SimpleNamespace(db=FakeDatabase()))
    interaction = FakeInteraction()
    interaction.response.deferred = True

    with patch("cogs.sheets.discord.Interaction", FakeInteraction):
        asyncio.run(cog._perform_sync(interaction, "Misho Iashvili"))

    message = interaction.followup.send.await_args.args[0]
    assert "imported from a file" in message
    assert "/sync character:Misho Iashvili url:<Google Sheet link>" in message

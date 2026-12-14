import asyncio
from types import SimpleNamespace

from cogs.voice_access import VoiceAccessCog


class FakeResponse:
    def __init__(self):
        self.deferred = []

    async def defer(self, **kwargs):
        self.deferred.append(kwargs)


class FakeDiceCog:
    def __init__(self):
        self.calls = []

    async def _perform_roll(self, *args, **kwargs):
        self.calls.append((args, kwargs))


def test_personal_legacy_run_preserves_keep_highest_and_modifier():
    dice = FakeDiceCog()
    bot = SimpleNamespace(get_cog=lambda name: dice if name == "DiceCog" else None)
    interaction = SimpleNamespace(response=FakeResponse())

    asyncio.run(VoiceAccessCog(bot)._run_personal_phrase(interaction, "?roll 3d6kh2+2"))

    assert interaction.response.deferred == [{"ephemeral": False}]
    assert dice.calls[0][0][1:4] == ("3d6kh2+2", None, 1)
    assert dice.calls[0][1]["is_hidden"] is False

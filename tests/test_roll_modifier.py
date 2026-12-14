import asyncio
from types import SimpleNamespace

from cogs.dice import DiceCog


class RecordingDiceService:
    def __init__(self):
        self.expressions = []

    def parse_and_roll(self, expression):
        self.expressions.append(expression)
        return 9, "(2, 3, 4)", None, 1, len(expression)


class FakeTarget:
    def __init__(self):
        self.author = SimpleNamespace(id=123, display_name="Player")
        self.messages = []

    async def send(self, message, **kwargs):
        self.messages.append(message)


def test_roll_modifier_is_appended_to_the_selected_expression():
    service = RecordingDiceService()
    target = FakeTarget()
    cog = DiceCog(SimpleNamespace(dice_service=service))

    asyncio.run(cog._perform_roll(target, "3d6kh2", None, 1, modifier=2))

    assert service.expressions == ["3d6kh2+2", "3d6kh2+2"]
    assert "3d6kh2+2" in target.messages[0]

from collections import deque
from types import SimpleNamespace

from bot import WithoutNumberBot


def test_command_trace_redacts_sensitive_option_values():
    bot = object.__new__(WithoutNumberBot)
    bot.command_traces = deque(maxlen=200)

    trace = bot._record_command_trace(
        source="slash",
        name="/ticket",
        user=SimpleNamespace(id=42),
        guild_id=1,
        channel_id=2,
        options={"description": "private report", "expression": "1d20+1"},
    )

    assert trace["options"] == {"description": "[redacted]", "expression": "1d20+1"}
    assert trace["at"].endswith("+00:00")
    assert list(bot.command_traces) == [trace]

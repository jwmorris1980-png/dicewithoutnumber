from types import SimpleNamespace

from bot import WithoutNumberBot
from cogs.dice import DiceCog


def test_dice_interaction_options_preserve_modifier_for_watchdog_recovery():
    interaction = SimpleNamespace(data={
        "name": "roll",
        "options": [
            {"name": "expression", "value": "1d20"},
            {"name": "modifier", "value": 1},
            {"name": "comment", "value": "attack"},
        ],
    })

    assert WithoutNumberBot._interaction_option_map(interaction) == {
        "expression": "1d20",
        "modifier": 1,
        "comment": "attack",
    }


def test_direct_roll_commands_accept_free_form_expressions_without_autocomplete():
    for command in (DiceCog.roll_slash, DiceCog.gmroll_slash):
        expression = command._params["expression"]
        assert expression.required
        assert expression.autocomplete is None

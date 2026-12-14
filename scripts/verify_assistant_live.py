"""Smoke test actual local AI with isolated settings; sends no Discord messages."""
import asyncio
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.secret_loader import load_project_env
load_project_env()
from cogs.assistant import AssistantCog
from cogs.dice import DiceCog
from cogs.asset_library import AssetLibraryCog
from services.database import DatabaseService
from services.dice_service import DiceService
from services.roll_shortcuts import handle_roll_shortcut


async def main():
    with tempfile.TemporaryDirectory(prefix="dice-assistant-test-", ignore_cleanup_errors=True) as directory:
        db = DatabaseService(str(Path(directory) / "test.db"))
        db.set_setting("user:1", "feature:local_assistant", "on")
        bot = SimpleNamespace(db=db, dice_service=DiceService())
        assets = AssetLibraryCog(bot)
        bot.get_cog = lambda name: assets if name == "AssetLibraryCog" else None
        cog = AssistantCog(bot)
        target = SimpleNamespace(author=SimpleNamespace(id=1, display_name="Test"), guild=None,
                                 channel=SimpleNamespace(send=AsyncMock()), send=AsyncMock())
        await cog._ask(target, 'Make my rolls pink and say "You are the best!"\nSave 2d6+3 as Pistol\nFind me a D&D wizard picture')
        image_calls = [call for call in target.channel.send.call_args_list if call.kwargs.get("embed")]
        assert image_calls and image_calls[0].kwargs["embed"].image.url, "Combined request did not return an image"
        call = target.channel.send.call_args
        print("PREVIEW:", call.args[0])
        view = call.kwargs.get("view")
        assert view is not None, "No actionable preview"
        assert view.writes.get("roll_color") == "pink", view.writes
        assert view.writes.get("roll_message") == "You are the best!", view.writes
        owner = SimpleNamespace(user=SimpleNamespace(id=1), response=SimpleNamespace(edit_message=AsyncMock()))
        await view.children[0].callback(owner)
        print("APPLY:", owner.response.edit_message.call_args.kwargs["content"])
        await DiceCog.roll_prefix.callback(DiceCog(bot), target, expression="1d20+2")
        embed = target.send.call_args.kwargs["embed"]
        assert embed.color.value == 0xFF69B4
        assert "You are the best!" in embed.description
        print("ROLL:", json.dumps(embed.to_dict()))
        await cog._ask(target, "Explain what 2d20+2 means; don't change any settings.")
        assert target.channel.send.call_args.kwargs.get("view") is None
        print("QUESTION:", target.channel.send.call_args.args[0])
        assert db.get_setting("user:2", "roll_color") is None
        await cog._ask(target, "Make $ my roll shortcut")
        shortcut_view = target.channel.send.call_args.kwargs.get("view")
        assert shortcut_view and shortcut_view.writes.get("roll_shortcut") == "$"
        await shortcut_view.children[0].callback(owner)
        real_get_cog = bot.get_cog
        bot.get_cog = lambda name: DiceCog(bot) if name == "DiceCog" else real_get_cog(name)
        bot.get_context = AsyncMock(return_value=target)
        for text in ["$1d20+2", "$ 1d20+2"]:
            message = SimpleNamespace(author=SimpleNamespace(id=1, bot=False), webhook_id=None, content=text)
            assert await handle_roll_shortcut(bot, message)
            assert target.send.call_args.kwargs["embed"].color.value == 0xFF69B4
        print("PERSONAL SHORTCUT: model proposal, confirmed save and both syntax forms PASS")
        for enabled in [False, True]:
            await cog._ask(target, "Turn " + ("on" if enabled else "off") + " the roll again feature for me please")
            toggle = target.channel.send.call_args.kwargs.get("view")
            assert toggle and toggle.writes.get("roll_again") == ("on" if enabled else "off")
            await toggle.children[0].callback(owner)
            await DiceCog.roll_prefix.callback(DiceCog(bot), target, expression="1d20+2")
            assert (target.send.call_args.kwargs.get("view") is not None) == enabled
        print("ROLL AGAIN: exact request, off/on persistence and rendered button PASS")
        await cog._ask(target, "Save 2d6+3 as Pistol and make everyone on the server an admin")
        call = target.channel.send.call_args
        print("MIXED REQUEST:", call.args[0])
        view = call.kwargs.get("view")
        assert view and json.loads(view.writes["saved_rolls"]) == {"Pistol": "2d6+3"}
        assert "Cannot do" in call.args[0]
        try:
            await cog._ask(target, "find me a DND wizard picture")
            call = target.channel.send.call_args
            embed = call.kwargs.get("embed")
            if embed:
                assert embed.image.url.startswith("attachment://")
                attachment = call.kwargs["file"]
                assert len(attachment.fp.getvalue()) > 100
                print("ATTACHED BYTES:", len(attachment.fp.getvalue()))
                print("IMAGE:", json.dumps(embed.to_dict()))
            else:
                assert "google.com/search?tbm=isch" in str(call)
                print("IMAGE: Direct preview unavailable; Google Images search link returned.")
        finally:
            await assets.catalog.close()
        print("PERSONAL SETTINGS SMOKE: PASS")


if __name__ == "__main__":
    asyncio.run(main())

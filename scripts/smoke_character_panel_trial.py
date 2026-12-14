import asyncio,json,sys,tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock,AsyncMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import discord
from services.database import DatabaseService
from services.dice_service import DiceService
from cogs.dice import DiceCog
from cogs.sheets import CharacterSheetCog
from cogs.character_panel_trial import CharacterPanelTrialCog,TEST_GUILD
async def main():
    with tempfile.TemporaryDirectory() as temp:
        bot=SimpleNamespace(db=DatabaseService(str(Path(temp)/'test.sqlite')),dice_service=DiceService())
        sheets=CharacterSheetCog(bot); dice=DiceCog(bot); cog=CharacterPanelTrialCog(bot)
        bot.get_cog=lambda name: {'CharacterSheetCog':sheets,'DiceCog':dice}.get(name)
        ev=MagicMock(spec=discord.Interaction)
        ev.user=SimpleNamespace(id=1,display_name='Trial test')
        ev.guild=SimpleNamespace(id=TEST_GUILD); ev.channel_id=2; ev.guild_id=TEST_GUILD; ev.channel=SimpleNamespace(id=2,category_id=None)
        ev.response=SimpleNamespace(defer=AsyncMock(),send_message=AsyncMock(),is_done=lambda:True)
        ev.followup=SimpleNamespace(send=AsyncMock())
        data=(Path(__file__).parent/'character-panel-sample.json').read_bytes()
        attachment=SimpleNamespace(size=len(data),read=AsyncMock(return_value=data))
        char, error = sheets._normalize_character_data(json.loads(data))
        assert not error
        await sheets._save_imported_character(ev,char,source_name='JSON')
        view=ev.followup.send.call_args.kwargs['view']
        char=bot.db.get_character(1,'Aria Reyes')
        assert char['attributes']['dexterity']==1 and char['skills']['notice']==1
        for label in ('Attack: Laser Pistol','Damage: Laser Pistol'):
            button=next(b for b in view.children if getattr(b,'label',None)==label)
            await button.callback(ev)
            message=ev.followup.send.call_args.args[0]
            assert 'Result:' in message and 'Laser Pistol' in message
            print(label+': PASS (real dice engine, isolated database, simulated Discord response)')
        import gc
        gc.collect()
        await sheets._send_sheet_embed(ev,bot.db.get_character(1,'Aria Reyes'),'combat')
        assert any(getattr(b,'label',None)=='Attack: Laser Pistol' for b in ev.followup.send.call_args.kwargs['view'].children)
        gc.collect()
        print('Normal import and sheet display automatically attach action buttons: PASS')
asyncio.run(main())

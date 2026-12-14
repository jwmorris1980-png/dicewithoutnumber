import asyncio, sys, tempfile, gc
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from services.database import DatabaseService
from services.sheet_drop import handle_sheet_drop
from cogs.sheets import CharacterSheetCog
async def main():
    with tempfile.TemporaryDirectory() as temp:
        bot=SimpleNamespace(db=DatabaseService(str(Path(temp)/'test.sqlite')))
        sheets=CharacterSheetCog(bot)
        bot.get_cog=lambda name:sheets if name=='CharacterSheetCog' else None
        msg=SimpleNamespace(guild=SimpleNamespace(id=1437247431560400928),author=SimpleNamespace(id=1,bot=False),webhook_id=None,
            channel=SimpleNamespace(id=2,category_id=None,send=AsyncMock()),attachments=[],
            content='https://docs.google.com/spreadsheets/d/1gdmk5pxrOh2xeUWVXufb11_-HM9tE3HhmQW-CY84SoY/edit?usp=drivesdk')
        assert await handle_sheet_drop(bot,msg)
        result=msg.channel.send.call_args
        print('IMPORT RESPONSE:',result.args[0])
        view=result.kwargs.get('view')
        assert view, 'No action buttons returned'
        print('BUTTONS:',[getattr(b,'label',None) for b in view.children])
        assert any(str(getattr(b,'label','')).startswith('Attack:') for b in view.children)
        gc.collect()
asyncio.run(main())

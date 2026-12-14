"""Update only the global /roll command's text on Discord (no bulk sync). Run from the app folder."""
import asyncio, json, os, sys
sys.path.insert(0, os.getcwd())
import aiohttp, discord
from discord.ext import commands
from services.secret_loader import load_project_env

DRY_RUN = '--apply' not in sys.argv


async def main():
    load_project_env()
    token = os.getenv('DISCORD_TOKEN')
    headers = {'Authorization': f'Bot {token}', 'Content-Type': 'application/json'}
    async with aiohttp.ClientSession() as session:
        async with session.get('https://discord.com/api/v10/users/@me', headers=headers) as r:
            app_id = int((await r.json())['id'])
        bot = commands.Bot(command_prefix='!', intents=discord.Intents.default(), application_id=app_id)
        await bot.load_extension('cogs.dice')
        new = next(c for c in bot.tree.get_commands() if c.name == 'roll').to_dict(bot.tree)
        url = f'https://discord.com/api/v10/applications/{app_id}/commands'
        async with session.get(url, headers=headers) as r:
            existing = await r.json()
        live = next((c for c in existing if c.get('name') == 'roll' and c.get('type', 1) == 1), None)
        if not live:
            print('No global /roll command found; nothing changed.')
            return
        live_opts = {o['name']: (o.get('type'), o.get('required', False)) for o in live.get('options', [])}
        new_opts = {o['name']: (o.get('type'), o.get('required', False)) for o in new.get('options', [])}
        if live_opts != new_opts:
            print('Options differ from live; refusing to patch.', live_opts, new_opts)
            return
        print('live expression text:', next(o['description'] for o in live['options'] if o['name'] == 'expression'))
        print('new  expression text:', next(o['description'] for o in new['options'] if o['name'] == 'expression'))
        print('total global commands (unchanged):', len(existing))
        if DRY_RUN:
            print('Dry run only.')
            return
        body = {'description': new['description'], 'options': new['options']}
        async with session.patch(f"{url}/{live['id']}", headers=headers, json=body) as r:
            print('PATCH /roll status:', r.status)
        async with session.get(url, headers=headers) as r:
            print('total global commands after:', len(await r.json()))


asyncio.run(main())

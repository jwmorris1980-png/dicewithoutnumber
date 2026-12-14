"""Register only /usage; preserve every unrelated global command."""
import asyncio
import os
from pathlib import Path
import sys

import aiohttp
import discord
from discord.ext import commands

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.secret_loader import load_project_env


async def main():
    load_project_env()
    token = os.environ['DISCORD_TOKEN']
    async with commands.Bot(command_prefix='!', intents=discord.Intents.none()) as bot:
        await bot.load_extension('cogs.usage')
        payload = bot.tree.get_command('usage').to_dict(bot.tree)
        async with aiohttp.ClientSession(headers={'Authorization': f'Bot {token}'}, timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.get('https://discord.com/api/v10/oauth2/applications/@me') as response:
                response.raise_for_status()
                app = await response.json()
            url = f"https://discord.com/api/v10/applications/{app['id']}/commands"
            async with session.get(url) as response:
                response.raise_for_status()
                before = await response.json()
            async with session.post(url, json=payload) as response:
                response.raise_for_status()
                created = await response.json()
            async with session.get(url) as response:
                response.raise_for_status()
                after = await response.json()
            other = lambda items: {(c['type'], c['name']): c['id'] for c in items if not (c['type'] == 1 and c['name'] == 'usage')}
            assert other(before) == other(after), 'Unrelated command set changed; investigate.'
            published = next(c for c in after if c['id'] == created['id'])
            assert set(published['integration_types']) == {0, 1}
            assert set(published['contexts']) == {0, 1, 2}
            print(f"Verified /usage for personal and server installs; {len(other(after))} unrelated commands preserved.")


if __name__ == '__main__':
    asyncio.run(main())

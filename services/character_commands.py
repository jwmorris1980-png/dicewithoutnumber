"""Small guild-only character shortcut trial; never overwrite other commands."""
import asyncio
import json
import re
import discord
from discord import app_commands
from cogs.ui.action_panel import PanelView

GUILD = 1437247431560400928
CHANNEL = 1478175946317103355
TARGET = f'guild:{GUILD}'
KEY = 'character_shortcut_trial'
DESCRIPTION = 'Select your imported character and show the trial roll buttons.'


def command_name(name):
    slug = re.sub(r'[^a-z0-9_-]+', '-', name.lower()).strip('-')[:32]
    if not slug:
        raise ValueError('This name needs a simple alias before it can become a slash command.')
    return slug


class CharacterCommands:
    def __init__(self, cog):
        self.cog, self.bot = cog, cog.bot
        self.lock = asyncio.Lock()
        self.commands = {}

    async def select(self, interaction, name):
        if not await self.cog.channel_trial.allowed(interaction):
            return
        names = self.bot.db.get_user_characters(interaction.user.id)
        matches = [n for n in names if n.casefold() == name.casefold()]
        if len(matches) != 1:
            await interaction.response.send_message(
                'Paste your public character share link here first, then use this command.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        self.bot.db.bind_character(interaction.user.id, CHANNEL, 'channel', matches[0])
        self.cog.channel_trial.select_character(interaction.user.id, matches[0])
        await self.cog.channel_trial.ensure_panel(move=True)
        await interaction.followup.send(f'{matches[0]}’s weapon buttons are now below the chat.',
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def register(self, name):
        slug = command_name(name)
        async with self.lock:
            saved = json.loads(self.bot.db.get_setting(TARGET, KEY, '{}'))
            if slug in saved and saved[slug].casefold() != name.casefold():
                raise ValueError('That character command name is already taken. Use /characterpanel to select yours.')
            if slug in self.commands:
                return slug
            guild = discord.Object(id=GUILD)
            if self.bot.tree.get_command(slug, guild=guild) or self.bot.tree.get_command(slug):
                raise ValueError('That name conflicts with an existing command. Use /characterpanel.')
            existing = await self.bot.http.get_guild_commands(self.bot.application_id, GUILD)
            remote = next((c for c in existing if c['name'] == slug and c.get('type', 1) == 1), None)
            if remote and not (slug in saved and remote.get('description') == DESCRIPTION):
                raise ValueError('That name conflicts with an existing server command. Use /characterpanel.')
            async def callback(interaction: discord.Interaction):
                await self.select(interaction, name)
            command = app_commands.Command(name=slug, description=DESCRIPTION, callback=callback)
            self.bot.tree.add_command(command, guild=guild)
            try:
                if not remote:
                    await self.bot.http.upsert_guild_command(self.bot.application_id, GUILD, command.to_dict(self.bot.tree))
            except Exception:
                self.bot.tree.remove_command(slug, guild=guild)
                raise
            saved[slug] = name
            self.bot.db.set_setting(TARGET, KEY, json.dumps(saved))
            self.commands[slug] = command
            return slug

    async def restore(self):
        saved = json.loads(self.bot.db.get_setting(TARGET, KEY, '{}'))
        for name in list(saved.values()) or ['Diego']:
            await self.register(name)

    def unload(self):
        for slug in self.commands:
            self.bot.tree.remove_command(slug, guild=discord.Object(id=GUILD))

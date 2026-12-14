"""Short channel game selectors and rules-aware initiative."""
from types import SimpleNamespace

import discord
from discord import app_commands
from discord.ext import commands

from services.channel_game import GAMES, SELECTORS, scope_for, selected_game, initiative_expression, initiative_help
from services.permissions import is_gm_context


class GameSessionCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def select(self, interaction, pack):
        scope = scope_for(interaction)
        if not scope:
            await interaction.response.send_message("Use this command in your game channel.", ephemeral=True)
            return
        db = self.bot.db
        current = db.get_setting(scope, "rules_pack")
        owner = db.get_setting(scope, "game_owner")
        ctx = SimpleNamespace(bot=self.bot, author=interaction.user,
                              guild=interaction.guild, channel=interaction.channel)
        can_manage = await is_gm_context(ctx)
        if current and current != pack and str(owner) != str(interaction.user.id) and not can_manage:
            await interaction.response.send_message(
                "Only this channel's game starter or a GM can change its game.", ephemeral=True)
            return
        # Re-selecting the active game must not transfer ownership.
        if not current or current != pack:
            db.set_setting(scope, "rules_pack", pack)
            db.set_setting(scope, "game_owner", str(interaction.user.id))
        title = GAMES[pack][0]
        await interaction.response.send_message(
            f"**{title}** is active in this channel. Play here and use `/initiative`, `/d`, and `/ask`.\n"
            + initiative_help(pack)
            + ("\nThe complete rules pack for this game is not loaded; `/ask` supports initiative guidance and reference links."
               if pack != "dnd-4e-phb" else ""),
            allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="dnd4e", description="Start D&D 4e in this channel.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def dnd4e(self, interaction: discord.Interaction):
        await self.select(interaction, "dnd-4e-phb")

    @app_commands.command(name="swn", description="Start Stars Without Number Revised in this channel.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def swn(self, interaction: discord.Interaction):
        await self.select(interaction, "swn")

    @app_commands.command(name="pathfinder1e", description="Start Pathfinder 1e in this channel.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def pathfinder1e(self, interaction: discord.Interaction):
        await self.select(interaction, "pathfinder1e")

    @app_commands.command(name="pathfinder2e", description="Start Pathfinder 2e in this channel.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def pathfinder2e(self, interaction: discord.Interaction):
        await self.select(interaction, "pathfinder2e")

    @app_commands.command(name="initiative", description="Roll initiative using this channel's selected game.")
    @app_commands.describe(modifier="Your TOTAL initiative modifier; defaults to +0, no sheet bonuses added")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def initiative(self, interaction: discord.Interaction, modifier: int = 0):
        try:
            expression, label = initiative_expression(selected_game(self.bot.db, interaction), modifier)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.defer()
        await self.bot.get_cog("DiceCog")._perform_roll(interaction, expression, label, 1)

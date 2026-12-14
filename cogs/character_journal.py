"""Opt-in channel character portraits and evolving activity cards."""

from __future__ import annotations

import asyncio
import logging
import os

import discord
from discord import app_commands
from discord.ext import commands

from services.character_journal_service import (
    clean_character_name,
    extract_introduced_name,
    portrait_prompt,
    summarize_events,
)
from services.visual_service import VisualService


logger = logging.getLogger("discord")
SUMMARY_EVERY_EVENTS = max(1, int(os.getenv("CHARACTER_JOURNAL_SUMMARY_EVERY", "5")))


class CharacterJournalCog(commands.GroupCog, group_name="characterjournal",
                          description="Watch a channel for named character activity."):
    def __init__(self, bot):
        self.bot = bot
        self.visuals = VisualService()
        self._pending_profiles: set[tuple[int, int, int]] = set()

    @staticmethod
    def _setting_key(guild_id, channel_id):
        return f"character_journal:{guild_id}:{channel_id}"

    def is_watching(self, guild_id, channel_id) -> bool:
        return self.bot.db.get_setting(self._setting_key(guild_id, channel_id), "enabled", "0") == "1"

    @app_commands.command(name="watch", description="Turn character portraits and recaps on or off in a channel.")
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.describe(enabled="Whether this channel should track named characters")
    async def watch(self, interaction: discord.Interaction, enabled: bool):
        if not interaction.guild_id or not interaction.channel_id:
            await interaction.response.send_message("Character journals need a server channel.", ephemeral=True)
            return
        self.bot.db.set_setting(
            self._setting_key(interaction.guild_id, interaction.channel_id), "enabled", "1" if enabled else "0"
        )
        state = "now watching" if enabled else "stopped watching"
        if not enabled:
            await interaction.response.send_message(f"Character journal {state} this channel.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        added = await self._backfill_channel(interaction.channel)
        await interaction.followup.send(
            f"Character journal {state} this channel; found {added} named character(s) in recent messages. "
            "Players can also use `/characterjournal character name:<name>` or `!character <name> | <appearance>`.",
            ephemeral=True,
        )

    @app_commands.command(name="status", description="Show named characters being tracked in this channel.")
    async def status(self, interaction: discord.Interaction):
        if not interaction.guild_id or not interaction.channel_id:
            await interaction.response.send_message("Character journals need a server channel.", ephemeral=True)
            return
        journals = self.bot.db.list_character_journals(interaction.guild_id, interaction.channel_id)
        if not journals:
            await interaction.response.send_message("No named characters are being tracked here yet.", ephemeral=True)
            return
        names = ", ".join(journal["character_name"] for journal in journals)
        await interaction.response.send_message(f"Tracking: **{names}**.", ephemeral=True)

    @app_commands.command(name="find", description="Find a named character tracked in this channel.")
    async def find(self, interaction: discord.Interaction, name: str):
        if not interaction.guild_id or not interaction.channel_id:
            await interaction.response.send_message("Character journals need a server channel.", ephemeral=True)
            return
        query = name.casefold().strip()
        matches = [journal for journal in self.bot.db.list_character_journals(
            interaction.guild_id, interaction.channel_id
        ) if query in journal["character_name"].casefold()]
        if not matches:
            await interaction.response.send_message(f"No tracked character matches **{name}**.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Matches: " + ", ".join(f"**{match['character_name']}**" for match in matches) + ".", ephemeral=True
        )

    @commands.group(name="characterjournal", invoke_without_command=True)
    @commands.has_permissions(manage_channels=True)
    async def journal_prefix(self, ctx):
        await ctx.send("Use `!characterjournal on`, `!characterjournal off`, or `/characterjournal status`.")

    @journal_prefix.command(name="on")
    async def journal_on(self, ctx):
        if not ctx.guild:
            return
        self.bot.db.set_setting(self._setting_key(ctx.guild.id, ctx.channel.id), "enabled", "1")
        await ctx.send("Character journal is now watching this channel.")

    @journal_prefix.command(name="off")
    async def journal_off(self, ctx):
        if not ctx.guild:
            return
        self.bot.db.set_setting(self._setting_key(ctx.guild.id, ctx.channel.id), "enabled", "0")
        await ctx.send("Character journal stopped watching this channel.")

    @commands.command(name="character", help="Name your character: !character Name | optional appearance")
    async def character_prefix(self, ctx, *, details=""):
        name, appearance = self._parse_details(details)
        if not name:
            await ctx.send("Use `!character Name | optional appearance` (names are required).")
            return
        if not ctx.guild or not self.is_watching(ctx.guild.id, ctx.channel.id):
            await ctx.send("A moderator must enable the character journal for this channel first.")
            return
        self._register(ctx.guild.id, ctx.channel.id, ctx.author.id, name, appearance)
        await ctx.send(f"Creating **{name}**'s portrait and story card…")
        self._queue_profile(ctx.channel, ctx.guild.id, ctx.author.id)

    @app_commands.command(name="character", description="Give your character a required name and create their story card.")
    @app_commands.describe(name="Your character's name", appearance="Optional portrait details")
    async def character_slash(self, interaction: discord.Interaction, name: str, appearance: str = ""):
        name = clean_character_name(name)
        if not name:
            await interaction.response.send_message("Use a character name of 2–60 letters, numbers, spaces, or apostrophes.", ephemeral=True)
            return
        if not interaction.guild_id or not interaction.channel_id or not self.is_watching(interaction.guild_id, interaction.channel_id):
            await interaction.response.send_message("A moderator must enable the character journal for this channel first.", ephemeral=True)
            return
        self._register(interaction.guild_id, interaction.channel_id, interaction.user.id, name, appearance)
        await interaction.response.send_message(f"Creating **{name}**'s portrait and story card…", ephemeral=True)
        self._queue_profile(interaction.channel, interaction.guild_id, interaction.user.id)

    @staticmethod
    def _parse_details(details):
        name, separator, appearance = (details or "").partition("|")
        return clean_character_name(name), appearance.strip() if separator else ""

    def _register(self, guild_id, channel_id, user_id, name, appearance):
        self.bot.db.save_character_journal(guild_id, channel_id, user_id, name, appearance)

    @staticmethod
    def _author_name(message):
        return clean_character_name(getattr(message.author, "display_name", ""))

    async def _backfill_channel(self, channel, limit=100):
        """Create cards from recent speaker names without needing a new post."""
        added = 0
        try:
            messages = [message async for message in channel.history(limit=limit, oldest_first=True)]
        except (discord.Forbidden, discord.HTTPException, AttributeError):
            logger.warning("Could not read character journal history for channel %s", getattr(channel, "id", "unknown"))
            return 0
        for message in messages:
            if message.author == self.bot.user or not message.content:
                continue
            journal = self.bot.db.get_character_journal(message.guild.id, channel.id, message.author.id)
            if not journal:
                name = extract_introduced_name(message.content) or self._author_name(message)
                if not name:
                    continue
                self._register(message.guild.id, channel.id, message.author.id, name, "")
                self._queue_profile(channel, message.guild.id, message.author.id)
                added += 1
            self.bot.db.add_character_journal_event(
                message.guild.id, channel.id, message.author.id, message.content, message.id
            )
        return added

    def _queue_profile(self, channel, guild_id, user_id):
        key = (int(guild_id), int(channel.id), int(user_id))
        if key not in self._pending_profiles:
            self._pending_profiles.add(key)
            asyncio.create_task(self._create_profile_card(channel, key))

    async def _create_profile_card(self, channel, key):
        guild_id, channel_id, user_id = key
        try:
            journal = self.bot.db.get_character_journal(guild_id, channel_id, user_id)
            if not journal:
                return
            image = await asyncio.to_thread(
                self.visuals.generate_image, portrait_prompt(journal["character_name"], journal["appearance"])
            )
            # Activity may arrive while image generation is in flight; render
            # the latest recap instead of overwriting it with a stale card.
            journal = self.bot.db.get_character_journal(guild_id, channel_id, user_id) or journal
            if journal.get("event_count"):
                journal["summary"] = summarize_events(
                    journal["character_name"],
                    self.bot.db.get_character_journal_events(guild_id, channel_id, user_id),
                )
            embed = self._card_embed(journal)
            if image and image.startswith("LOCAL_FILE::"):
                file = discord.File(image.removeprefix("LOCAL_FILE::"), filename="character-portrait.png")
                embed.set_image(url="attachment://character-portrait.png")
                sent = await channel.send(embed=embed, file=file)
                image = sent.attachments[0].url if sent.attachments else ""
            else:
                if image:
                    embed.set_image(url=image)
                sent = await channel.send(embed=embed)
            self.bot.db.update_character_journal_card(
                guild_id, channel_id, user_id, portrait_url=image or "", summary_message_id=sent.id
            )
        except Exception:
            logger.exception("Could not create character journal card")
        finally:
            self._pending_profiles.discard(key)

    def _card_embed(self, journal):
        summary = journal.get("summary") or f"{journal['character_name']}'s story has not recorded any actions yet."
        embed = discord.Embed(title=f"Character Chronicle: {journal['character_name']}", description=summary,
                              color=discord.Color.teal())
        embed.set_footer(text=f"Updates every {SUMMARY_EVERY_EVENTS} recorded messages")
        portrait = journal.get("portrait_url")
        if portrait:
            embed.set_image(url=portrait)
        return embed

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author == self.bot.user or not message.content:
            return
        if not self.is_watching(message.guild.id, message.channel.id):
            return
        if message.content.startswith(("!character", "!characterjournal", "!cj", "/character")):
            return
        journal = self.bot.db.get_character_journal(message.guild.id, message.channel.id, message.author.id)
        if not journal:
            name = extract_introduced_name(message.content) or self._author_name(message)
            if not name:
                return
            self._register(message.guild.id, message.channel.id, message.author.id, name, "")
            self.bot.db.add_character_journal_event(
                message.guild.id, message.channel.id, message.author.id, message.content, message.id
            )
            await message.channel.send(
                f"I found **{name}**. Creating their portrait and story card… "
                "Use `!character Name | appearance` or `/characterjournal character` to refine it."
            )
            self._queue_profile(message.channel, message.guild.id, message.author.id)
            return
        count = self.bot.db.add_character_journal_event(
            message.guild.id, message.channel.id, message.author.id, message.content, message.id
        )
        if count % SUMMARY_EVERY_EVENTS == 0:
            await self._refresh_summary(message.channel, journal)

    async def _refresh_summary(self, channel, journal):
        events = self.bot.db.get_character_journal_events(
            journal["guild_id"], journal["channel_id"], journal["user_id"]
        )
        summary = summarize_events(journal["character_name"], events)
        self.bot.db.update_character_journal_card(
            journal["guild_id"], journal["channel_id"], journal["user_id"], summary=summary
        )
        message_id = journal.get("summary_message_id")
        if not message_id:
            return
        try:
            card = self.bot.db.get_character_journal(journal["guild_id"], journal["channel_id"], journal["user_id"])
            card_message = await channel.fetch_message(int(message_id))
            await card_message.edit(embed=self._card_embed(card))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            logger.warning("Could not update character journal card for %s", journal["character_name"])


class CharacterLookupCog(commands.Cog):
    """Fast private lookup for a character indexed anywhere in this server."""

    def __init__(self, bot):
        self.bot = bot

    @staticmethod
    def _match(journals, query):
        query = str(query or "").casefold().strip()
        if not query:
            return None
        return next(
            (journal for journal in journals if journal["character_name"].casefold() == query),
            next((journal for journal in journals if query in journal["character_name"].casefold()), None),
        )

    def _find(self, guild_id, name):
        return self._match(self.bot.db.list_server_character_journals(guild_id), name)

    async def _find_or_backfill(self, guild_id, channel, name):
        """Make the first short lookup useful without a separate setup step."""
        journal = self._find(guild_id, name)
        if journal:
            return journal
        journal_cog = self.bot.get_cog("CharacterJournalCog")
        if journal_cog:
            await journal_cog._backfill_channel(channel)
        return self._find(guild_id, name)

    def _embed(self, journal):
        journal_cog = self.bot.get_cog("CharacterJournalCog")
        if journal_cog:
            return journal_cog._card_embed(journal)
        embed = discord.Embed(title=f"Character Chronicle: {journal['character_name']}",
                              description=journal.get("summary") or "No recorded actions yet.",
                              color=discord.Color.teal())
        if journal.get("portrait_url"):
            embed.set_image(url=journal["portrait_url"])
        return embed

    @app_commands.command(name="cj", description="Privately look up a character in this server.")
    @app_commands.describe(name="Character name, for example Winny")
    async def cj_slash(self, interaction: discord.Interaction, name: str):
        if not interaction.guild_id or not interaction.channel_id:
            await interaction.response.send_message("Character lookup needs a server channel.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        journal = await self._find_or_backfill(interaction.guild_id, interaction.channel, name)
        if not journal:
            await interaction.followup.send(f"No character named **{name}** is indexed here.", ephemeral=True)
            return
        await interaction.followup.send(embed=self._embed(journal), ephemeral=True)

    @commands.command(name="cj", help="Look up a character: !cj Winny")
    async def cj_prefix(self, ctx, *, name=""):
        if not ctx.guild or not name.strip():
            await ctx.send("Use `!cj <character name>`, for example `!cj Winny`.")
            return
        journal = await self._find_or_backfill(ctx.guild.id, ctx.channel, name)
        if not journal:
            await ctx.send(f"No character named **{name}** is indexed here.")
            return
        await ctx.send(embed=self._embed(journal))


async def setup(bot):
    await bot.add_cog(CharacterJournalCog(bot))
    await bot.add_cog(CharacterLookupCog(bot))

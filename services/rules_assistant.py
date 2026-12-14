"""Rules routing and confirmed profile changes, isolated from action planning."""
import re
from types import SimpleNamespace

import discord

from services.channel_game import GAMES, scope_for, initiative_help
from services.permissions import is_gm
from services.rules_library import RulesLibrary, explicit_edition, is_rules_request

KEY = "rules_pack"
CHOOSE = "Which D&D rules should I use: **4e (Player’s Handbook)**, **2014 (SRD 5.1)** or **2024 (SRD 5.2.1)**? Include the year in your question, or ask `use D&D 2024 rules for me` to save a default."


def context(bot, target):
    return SimpleNamespace(bot=bot, author=getattr(target, "user", None) or target.author,
                           guild=getattr(target, "guild", None), channel=getattr(target, "channel", None))


async def is_gm_context(ctx):
    # Reuse the deployed authorization policy for both slash and message inputs.
    if not ctx.guild or not getattr(ctx.author, "guild_permissions", None):
        return False
    return is_gm(SimpleNamespace(user=ctx.author, client=ctx.bot,
                                 guild=ctx.guild, channel=ctx.channel))


class RulesProfileView(discord.ui.View):
    def __init__(self, bot, target, scope, pack, channel_scope):
        super().__init__(timeout=180)
        self.bot, self.scope, self.pack = bot, scope, pack
        ctx = context(bot, target)
        self.user_id = ctx.author.id
        self.channel_id = getattr(ctx.channel, "id", None)
        self.guild_id = getattr(ctx.guild, "id", None)
        self.channel_scope = channel_scope
        self.original = bot.db.get_setting(scope, KEY)
        self.used = False

    @discord.ui.button(label="Use these rules", style=discord.ButtonStyle.primary)
    async def apply(self, interaction, button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Only the requester can confirm this.", ephemeral=True)
            return
        if self.used:
            await interaction.response.send_message("This preview was already handled.", ephemeral=True)
            return
        if self.channel_scope and (interaction.channel_id != self.channel_id or
                                   interaction.guild_id != self.guild_id or
                                   not await is_gm_context(context(self.bot, interaction))):
            await interaction.response.send_message("You need GM permission in the original channel.", ephemeral=True)
            return
        self.used = True
        if self.bot.db.get_setting(self.scope, KEY) != self.original:
            message = "The rules profile changed since this preview. Nothing saved; please ask again."
        else:
            self.bot.db.set_setting(self.scope, KEY, self.pack)
            message = (f"Saved {self.pack} for {'this channel' if self.channel_scope else 'your personal default'}. Characters and encounters are unchanged."
                       if self.bot.db.get_setting(self.scope, KEY) == self.pack else "Could not verify the rules profile. Please ask again.")
        await interaction.response.edit_message(content=message, view=None, allowed_mentions=discord.AllowedMentions.none())
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Only the requester can cancel this.", ephemeral=True)
            return
        self.used = True
        await interaction.response.edit_message(content="Cancelled; rules unchanged.", view=None)
        self.stop()


class RulesAssistant:
    def __init__(self, bot, library=None):
        self.bot = bot
        self.library = library or RulesLibrary()

    async def handle(self, target, question):
        ctx = context(self.bot, target)
        personal = f"user:{ctx.author.id}"
        channel = scope_for(target)
        profile = (self.bot.db.get_setting(channel, KEY) if channel else None) or self.bot.db.get_setting(personal, KEY)
        # Explicit game names override a channel default; never answer Pathfinder from a D&D pack.
        other = re.search(r"\b(?:pathfinder\s*([12])(?:e|nd edition|st edition)?|swn|stars without number)\b", question, re.I)
        selected = (f"pathfinder{other[1]}e" if other and other[1] else "swn" if other else None)
        if re.search(r"\bpathfinder\b", question, re.I) and not selected:
            return "Choose Pathfinder 1e or 2e: `/pathfinder1e` or `/pathfinder2e`.", None
        pack_context = selected or explicit_edition(question) or profile
        if pack_context in GAMES and re.search(r"\binitiative\b", question, re.I):
            return initiative_help(pack_context), None
        if pack_context in {"swn", "pathfinder1e", "pathfinder2e"} and (
                other or is_rules_request(question, profile) or re.search(r"\b(?:attack|damage|spell|feat|skill|combat|saving|perception|actions?|ac)\b", question, re.I)):
            url = {"swn": "https://sine-nomine-publishing.myshopify.com/", "pathfinder1e": "https://aonprd.com/", "pathfinder2e": "https://2e.aonprd.com/"}[pack_context]
            return f"**{GAMES[pack_context][0]}** is selected. Full rulebook lookup is not loaded for this game yet. [Rules reference]({url}). Initiative and ordinary dice rolls are available; I won't substitute another game's rules.", None
        if not is_rules_request(question, profile):
            return None
        if re.search(r"\bpathfinder\b|\bfallout\b", question, re.I):
            return "That game's verified rules pack is not loaded. I won't substitute D&D rules. Ordinary dice expressions still work.", None
        edition = explicit_edition(question)
        if edition == "conflict":
            return "Please ask about one D&D edition at a time. " + CHOOSE, None
        pack = edition or profile
        if not pack:
            return CHOOSE, None
        # Narrow grammar keeps model output from granting profile-write authority.
        change = re.fullmatch(r"(?:please\s+)?(?:use|set|switch to)\s+(?:d&d|dnd)\s+(?:4e|4th(?: edition)?|fourth edition|2014|2024|srd\s*5\.(?:1|2\.1))\s+rules\s+for\s+(me|this channel)[.! ]*", question, re.I)
        if change:
            channel_scope = change[1].lower() == "this channel"
            if channel_scope and (not channel or not await is_gm_context(ctx)):
                return "Only a GM can change this channel's rules profile. You can set a personal default instead.", None
            try:
                manifest = self.library.load(pack)[0]
            except (OSError, ValueError, KeyError, TypeError):
                return "That rules pack is unavailable or failed its integrity check. Nothing changed.", None
            view = RulesProfileView(self.bot, target, channel if channel_scope else personal, pack, channel_scope)
            return f"Use **{manifest['title']}** for {'this channel' if channel_scope else 'your personal default'}? Nothing saved yet; characters and encounters will not change.", view
        if re.search(r"\b(?:save|set|change|turn|make my|use .* for (?:me|this channel))\b", question, re.I):
            return "Please ask the rules question and settings change separately. Nothing changed. To select rules, say `use D&D 2024 rules for me` or `use D&D 2024 rules for this channel`.", None
        try:
            manifest, passages = self.library.search(pack, question)
            return self.library.render(manifest, passages), None
        except (OSError, ValueError, KeyError, TypeError):
            return "The selected rules pack is unavailable or failed its integrity check. I won't answer from another edition or model memory.", None

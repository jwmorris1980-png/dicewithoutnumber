"""Private aggregate usage reporting. No messages or identity in analytics."""
import asyncio
import logging
import os
from collections import OrderedDict

import discord
from discord import app_commands
from discord.ext import commands

from services.usage_analytics import UsageAnalytics, read_report, format_report

logger = logging.getLogger(__name__)


class UsageCog(commands.Cog):
    def __init__(self, bot, *, testing=None):
        self.bot = bot
        self.testing = bool(os.getenv('DICEWITHOUTNUMBER_TESTING')) if testing is None else testing
        self.service = None
        self.owner_ids = set()
        self.degraded = True
        self.task = None
        self.requests = OrderedDict()
        self.excluded_messages = OrderedDict()

    def exclude_message(self, message_id):
        """Exclude messages internally converted from the separate voice/no-prefix path."""
        self.excluded_messages[message_id] = True
        if len(self.excluded_messages) > 10000:
            self.excluded_messages.popitem(last=False)

    async def cog_load(self):
        # Command sync constructs a metadata-only bot without a database.
        if not self.testing and getattr(getattr(self.bot, 'db', None), 'db_path', None):
            self.task = asyncio.create_task(self.maintain())

    def cog_unload(self):
        if self.task:
            self.task.cancel()

    async def maintain(self):
        await self.bot.wait_until_ready()
        # cog_load runs before Discord finishes injecting app commands. Do not
        # start an orphan collector if registration failed (for example at 100).
        if self.bot.get_cog('UsageCog') is not self:
            return
        while True:
            try:
                if not self.owner_ids:
                    info = await self.bot.application_info()
                    self.owner_ids = {info.owner.id}
                    self.owner_ids.update(getattr(self.bot, 'owner_ids', None) or ())
                if self.service is None:
                    self.service = await asyncio.to_thread(UsageAnalytics, self.bot.db.db_path)
                ready = self.bot.is_ready()
                await asyncio.to_thread(self.service.heartbeat, ready and not self.degraded)
                self.degraded = not ready
            except asyncio.CancelledError:
                raise
            except Exception:
                self.degraded = True
                logger.warning('Usage collection unavailable; no identifying diagnostic recorded.')
            await asyncio.sleep(30)

    @property
    def status(self):
        return 'healthy' if self.service and self.owner_ids and not self.degraded else 'degraded'

    async def record(self, target, feature, outcome=None):
        try:
            if self.testing:
                return
            user = getattr(target, 'user', None) or getattr(target, 'author', None)
            message = getattr(target, 'message', None) or target
            # An interaction has a message for component callbacks; use its interaction ID.
            interaction = hasattr(target, 'user') and hasattr(target, 'response')
            event_id = getattr(target if interaction else message, 'id', None)
            if not user or not event_id or getattr(user, 'bot', False):
                return
            if not interaction and getattr(message, 'webhook_id', None):
                return
            if not interaction and event_id in self.excluded_messages:
                return
            if not self.owner_ids or self.service is None:
                self.degraded = True
                return
            if user.id in self.owner_ids:
                return
            if self.bot.db.get_setting(f'user:{user.id}', 'feature:bot_interactions') == 'off':
                return
            # Request IDs exist only in bounded process memory, never analytics tables.
            # Message objects use slots and cannot carry arbitrary receipt attributes.
            event = f'{"interaction" if interaction else "message"}:{event_id}'
            receipt = self.requests.get(event)
            if receipt is None:
                feature = {'d': 'roll', 'r': 'roll'}.get(feature, feature)
                receipt = await asyncio.to_thread(self.service.begin, user.id, event, feature)
                self.requests[event] = receipt
                if len(self.requests) > 10000:
                    self.requests.popitem(last=False)
            if outcome:
                await asyncio.to_thread(self.service.finish, receipt, outcome)
        except Exception:
            self.degraded = True
            logger.warning('Usage event not recorded; command continues without identifying logs.')

    def slash_feature(self, interaction):
        if interaction.type != discord.InteractionType.application_command:
            return None
        data = interaction.data or {}
        # Resolve only against registered definitions, not arbitrary submitted names.
        command = self.bot.tree.get_command(data.get('name', ''))
        options = data.get('options', [])
        while isinstance(command, app_commands.Group):
            sub = next((o for o in options if o.get('type') in (1, 2)), None)
            if sub is None:
                return None
            command = command.get_command(sub.get('name', ''))
            options = sub.get('options', [])
        return command.qualified_name if command else None

    @commands.Cog.listener()
    async def on_interaction(self, interaction):
        feature = self.slash_feature(interaction)
        if feature:
            await self.record(interaction, feature)

    @commands.Cog.listener()
    async def on_app_command_completion(self, interaction, command):
        await self.record(interaction, command.qualified_name, 'returned')

    @commands.Cog.listener()
    async def on_command(self, ctx):
        if ctx.command:
            await self.record(ctx, ctx.command.qualified_name)

    @commands.Cog.listener()
    async def on_command_completion(self, ctx):
        if ctx.command:
            await self.record(ctx, ctx.command.qualified_name, 'returned')

    @commands.Cog.listener()
    async def on_command_error(self, ctx, error):
        if ctx.command and not isinstance(error, commands.CommandNotFound):
            outcome = 'rejected' if isinstance(error, (commands.CheckFailure, commands.UserInputError)) else 'failed'
            await self.record(ctx, ctx.command.qualified_name, outcome)

    @commands.Cog.listener()
    async def on_usage_slash_error(self, interaction, error):
        feature = self.slash_feature(interaction)
        if feature:
            outcome = 'rejected' if isinstance(error, (app_commands.CheckFailure, app_commands.TransformerError)) else 'failed'
            await self.record(interaction, feature, outcome)

    @app_commands.command(name='usage', description='View private daily usage totals (bot owner only).')
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def usage(self, interaction: discord.Interaction):
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message('This report is restricted to the bot owner.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            report = await asyncio.to_thread(read_report, self.bot.db.db_path)
            if report.get('available') and self.degraded:
                report['healthy'] = False
            embed = discord.Embed(title='Private usage report', description=format_report(report))
            await interaction.followup.send(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            await interaction.followup.send('Usage report unavailable; this does not mean zero users.', ephemeral=True)


async def setup(bot):
    await bot.add_cog(UsageCog(bot))

import datetime
import logging
import secrets

import discord
from discord import app_commands
from discord.ext import commands

logger = logging.getLogger("discord")

class TicketReplyModal(discord.ui.Modal, title="Reply to support ticket"):
    message = discord.ui.TextInput(label="Message", style=discord.TextStyle.paragraph, max_length=1200)

    def __init__(self, cog, ticket_id):
        super().__init__()
        self.cog = cog
        self.ticket_id = ticket_id

    async def on_submit(self, interaction):
        await self.cog._owner_reply(interaction, self.ticket_id, str(self.message))


class TicketOwnerView(discord.ui.View):
    def __init__(self, cog, ticket_id):
        super().__init__(timeout=900)
        self.cog = cog
        self.ticket_id = ticket_id

    async def interaction_check(self, interaction):
        if await self.cog._is_owner(interaction.user):
            return True
        await interaction.response.send_message("These ticket controls are restricted to the bot owner.", ephemeral=True)
        return False

    @discord.ui.button(label="Reply", style=discord.ButtonStyle.primary)
    async def reply(self, interaction, button):
        await interaction.response.send_modal(TicketReplyModal(self.cog, self.ticket_id))

    @discord.ui.button(label="Close as fixed", style=discord.ButtonStyle.success)
    async def close(self, interaction, button):
        await self.cog._owner_reply(interaction, self.ticket_id, "This issue has been fixed.", close=True)

    @discord.ui.button(label="Reopen", style=discord.ButtonStyle.secondary)
    async def reopen(self, interaction, button):
        self.cog.bot.db.set_support_ticket_status(self.ticket_id, "open")
        await self.cog._respond(interaction, f"Ticket **{self.ticket_id}** reopened.")


class TicketCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def _is_owner(self, user):
        app = await self.bot.application_info()
        # Team-owned apps expose a placeholder in app.owner, not the human owner.
        team = getattr(app, "team", None)
        owner_id = team.owner_id if team is not None else app.owner.id
        return user.id == owner_id

    @commands.Cog.listener()
    async def on_interaction(self, interaction):
        if interaction.type != discord.InteractionType.component or not interaction.guild_id or not interaction.message:
            return
        if not (interaction.message.content or '').startswith(('**Character sheet**', '**Your characters**', '**Manage character', '**Quick rolls')):
            return
        controls = [item for row in interaction.message.components for item in getattr(row, 'children', [])]
        clicked = next((item for item in controls if getattr(item, 'custom_id', None) == interaction.data.get('custom_id')), None)
        if clicked:
            from services.panel_diagnostics import record
            record(self.bot, interaction, 'Clicked ' + (getattr(clicked, 'label', None) or 'menu'), controls)

    async def _respond(self, target, message, *, ephemeral=True):
        if isinstance(target, discord.Interaction):
            if not target.response.is_done():
                await target.response.send_message(message, ephemeral=ephemeral)
            else:
                await target.followup.send(message, ephemeral=ephemeral)
        else:
            await target.send(message)

    def _ticket_id(self):
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M")
        return f"{stamp}-{secrets.randbelow(1000):03d}"

    def _location(self, ticket):
        if not ticket.get("guild_id"):
            return "Personal install / DM"
        location = f"{ticket.get('guild_name') or 'Unknown Server'} ({ticket['guild_id']})"
        if ticket.get("channel_id"):
            location += f" / #{ticket.get('channel_name') or 'unknown'} ({ticket['channel_id']})"
        return location

    def _render_ticket(self, ticket):
        lines = [
            f"🎫 **Support Ticket {ticket['ticket_id']}** [{ticket['status'].upper()}]",
            f"**User:** {ticket.get('user_name')} ({ticket['user_id']})",
            f"**Location:** {self._location(ticket)}",
        ]
        if ticket.get("command_name"):
            lines.append(f"**Command or feature:** {ticket['command_name']}")
        lines.append("**Conversation:**")
        for message in ticket.get("messages", []):
            role = "Owner" if message["author_role"] == "owner" else "Reporter"
            content = str(message["content"]).replace("\n", " ")
            lines.append(f"- **{role}:** {content}")
        rendered = "\n".join(lines)
        return rendered[:1950] + ("..." if len(rendered) > 1950 else "")

    async def _notify_owner(self, ticket):
        report = self._render_ticket(ticket)
        await self.bot.send_alert(report)
        await self.bot.alert_owner(report)

    async def _reporter_left_ticket_guild(self, ticket):
        guild_id = ticket.get("guild_id")
        if not guild_id:
            return False
        guild = self.bot.get_guild(int(guild_id)) if hasattr(self.bot, "get_guild") else None
        if not guild or guild.get_member(int(ticket["user_id"])):
            return False
        try:
            await guild.fetch_member(int(ticket["user_id"]))
        except discord.NotFound:
            return True
        except discord.HTTPException as exc:
            logger.warning("Ticket %s membership check failed: %s", ticket["ticket_id"], exc)
        return False

    async def _submit(self, target, details, command=None, ticket_id=None):
        is_interaction = isinstance(target, discord.Interaction)
        user = target.user if is_interaction else target.author
        guild = target.guild
        channel = target.channel
        if is_interaction and not target.response.is_done():
            await target.response.defer(ephemeral=True)

        details = " ".join((details or "").strip().split())
        command = " ".join((command or "").strip().split()) or None
        ticket_id = (ticket_id or "").strip()
        if len(details) < 5:
            await self._respond(target, "Please include a short description of what went wrong.")
            return

        if ticket_id:
            ticket = self.bot.db.get_support_ticket(ticket_id)
            if not ticket or str(ticket["user_id"]) != str(user.id):
                await self._respond(target, f"I could not find ticket `{ticket_id}` for your account.")
                return
            if ticket["status"] == "closed":
                await self._respond(target, f"Ticket `{ticket_id}` is closed. Please open a new ticket.")
                return
            self.bot.db.add_support_ticket_message(ticket_id, user.id, str(user), "reporter", details[:1200])
            ticket = self.bot.db.get_support_ticket(ticket_id)
            await self._notify_owner(ticket)
            await self._respond(
                target,
                f"Your follow-up was added to ticket **{ticket_id}**. "
                "The automated repair monitor will re-check the ticket shortly.",
            )
            return

        ticket_id = self._ticket_id()
        self.bot.db.create_support_ticket(
            ticket_id=ticket_id,
            user_id=user.id,
            user_name=str(user),
            guild_id=guild.id if guild else None,
            guild_name=guild.name if guild else None,
            channel_id=channel.id if channel else None,
            channel_name=getattr(channel, "name", None),
            command_name=command,
            details=details[:1200],
        )
        await self._notify_owner(self.bot.db.get_support_ticket(ticket_id))
        await self._respond(
            target,
            f"Ticket **{ticket_id}** entered the automated investigation queue. "
            "The repair monitor will inspect it shortly and will only close it after a verified fix or owner response.\n"
            f"Add more information later with `/ticket details:<message> ticket_id:{ticket_id}`.",
        )

    async def _owner_reply(self, target, ticket_id, message, close=False):
        user = target.user if isinstance(target, discord.Interaction) else target.author
        if isinstance(target, discord.Interaction) and not target.response.is_done():
            await target.response.defer(ephemeral=True)
        if not await self._is_owner(user):
            await self._respond(target, "This command is restricted to the bot owner.")
            return

        ticket = self.bot.db.get_support_ticket(ticket_id)
        if not ticket:
            await self._respond(target, f"Ticket `{ticket_id}` was not found.")
            return

        message = " ".join((message or "").strip().split())
        if close and await self._reporter_left_ticket_guild(ticket):
            if message:
                self.bot.db.add_support_ticket_message(ticket_id, user.id, str(user), "owner", message[:1200])
            self.bot.db.set_support_ticket_status(ticket_id, "closed")
            await self._respond(
                target,
                f"Ticket **{ticket_id}** closed. Reporter has left the originating server, so no DM was sent.",
            )
            return

        if self.bot.db.get_setting(f"user:{ticket['user_id']}", "feature:bot_interactions") == "off":
            await self._respond(target, f"Ticket **{ticket_id}** reporter has opted out of DICE contact. No DM sent; ticket unchanged.")
            return

        delivered = False
        try:
            reporter = self.bot.get_user(int(ticket["user_id"])) or await self.bot.fetch_user(int(ticket["user_id"]))
            status_text = "\n\nThis ticket is now closed." if close else ""
            followup_text = "" if close else f"\n\nReply with `/ticket details:<message> ticket_id:{ticket_id}`."
            await reporter.send(
                f"🎫 **Update for ticket {ticket_id}**\n"
                f"{message or 'Your ticket has been closed.'}{status_text}{followup_text}"
            )
            delivered = True
        except (discord.Forbidden, discord.HTTPException, discord.NotFound) as exc:
            logger.warning("Ticket %s reporter DM failed: %s", ticket_id, exc)
        except Exception:
            logger.exception("Ticket %s reporter DM failed unexpectedly", ticket_id)

        if message:
            self.bot.db.add_support_ticket_message(ticket_id, user.id, str(user), "owner", message[:1200])
        closed = close and delivered
        if closed:
            self.bot.db.set_support_ticket_status(ticket_id, "closed")

        action = "closed" if closed else "replied to"
        if close and not delivered:
            delivery = "DM delivery failed, so the ticket remains open."
        else:
            delivery = "Reporter notified by DM." if delivered else "DM delivery failed."
        await self._respond(target, f"Ticket **{ticket_id}** {action}. {delivery}")

    @app_commands.command(name="admin", description="Owner only: send an application-wide fix request to the repair queue.")
    @app_commands.describe(request="Describe the fix or information you want the repair monitor to investigate.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def admin_slash(self, interaction: discord.Interaction, request: str):
        await interaction.response.defer(ephemeral=True)
        if not await self._is_owner(interaction.user):
            await self._respond(interaction, "This command is only for the bot owner. Use /ticket to report a problem.")
            return
        request=request.strip()
        if request.casefold() in {'mirror', 'mirror off'}:
            from services.panel_diagnostics import watchers, SETTING
            key = (interaction.guild_id, interaction.channel_id)
            if not interaction.guild_id:
                await self._respond(interaction, 'Open the mirror in the player’s server channel.')
                return
            if request.casefold() == 'mirror off':
                watchers.pop(key, None)
                await self._respond(interaction, 'Private mirror stopped for this channel.')
                return
            if self.bot.db.get_setting('application', SETTING) == 'off':
                await self._respond(interaction, 'Enable server diagnostics with /admin request:buttons on first.')
                return
            await interaction.edit_original_response(content='Private mirror ready. Waiting for a player to open or use their sheet in this channel.')
            watchers[key] = interaction
            return
        if request.casefold() == 'characters':
            guild = interaction.guild
            if not guild:
                await self._respond(interaction, 'Run this in the server whose characters you want to inspect.')
                return
            from cogs.ui.channel_roll_trial import ChannelRollTrial, MovingCharacterView
            import io
            db = self.bot.db
            roster = {(str(c['user_id']), c['name']) for c in db.list_server_characters(guild.id)}
            targets = {str(c.id) for c in [*guild.channels, *guild.threads]} | {str(interaction.channel_id)}
            with db._get_connection() as conn:
                roster.update((uid, name) for uid, name, target in conn.execute(
                    'SELECT user_id, character_name, target_id FROM character_bindings') if target in targets)
            trial = ChannelRollTrial(self.bot, guild.id, interaction.channel_id)
            trial.public = False
            lines = []
            for uid, name in sorted(roster, key=lambda pair: (pair[1].casefold(), pair[0])):
                char = db.get_character(uid, name)
                if not char:
                    continue
                lines.append(f"\n{name} · player <@{uid}> · {char.get('class','')} · level {char.get('level','?')} · HP {char.get('hp','?')} · AC {char.get('ac','?')}")
                for section in ('combat', 'skills', 'powers'):
                    view = MovingCharacterView(trial, int(uid), name, section=section)
                    if section != 'powers' or view.bear_key:
                        actions = [f'{label}: {expr}' if expr is not None else f'{label} (enter sheet bonus or use effect)' for label, expr in view.actions]
                        lines.append(section.title() + ' — ' + (' | '.join(actions) or 'No saved actions'))
                    view.stop()
            report = '\n'.join(lines) or 'No characters have been registered or bound in this server yet.'
            kwargs = dict(ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            if len(report) > 1900:
                await interaction.followup.send('Server characters and their available actions', file=discord.File(io.BytesIO(report.encode()), filename='server-characters-and-actions.txt'), **kwargs)
            else:
                await interaction.followup.send(report, **kwargs)
            return
        if request.lower() in {'buttons', 'buttons off', 'buttons on'}:
            from services.panel_diagnostics import SETTING, events, failures
            mode = request.lower()
            if mode != 'buttons':
                self.bot.db.set_setting('application', SETTING, mode.split()[-1])
                if mode == 'buttons off':
                    events.clear()
                    from services.panel_diagnostics import watchers
                    watchers.clear()
            enabled = self.bot.db.get_setting('application', SETTING) != 'off'
            report = 'Server button diagnostics ' + ('on' if enabled else 'off')
            for entry in [*reversed(failures(self.bot, interaction.guild_id)), *reversed(events)]:
                if len(report) + len(entry) > 1950:
                    break
                report += '\n\n' + entry
            await interaction.followup.send(report, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        if not 5<=len(request)<=1000:
            await self._respond(interaction, "Describe your request in 5–1000 characters.")
            return
        details=f"Owner admin request. Scope: application-wide. Bot ready: {self.bot.is_ready()}. Request: {request}"
        await self._submit(interaction, details, command="Admin / application-wide request")

    @app_commands.command(name="ticket", description="Open or follow up on a support ticket.")
    @app_commands.describe(
        details="Describe what happened or add follow-up information.",
        command="Optional command or feature that failed, such as /sheet.",
        ticket_id="Optional existing ticket number for a follow-up.",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def ticket_slash(self, interaction: discord.Interaction, details: str, command: str = None, ticket_id: str = None):
        await self._submit(interaction, details, command, ticket_id)

    @commands.command(name="ticket", help="Open a ticket. Usage: !ticket /sheet did not respond")
    async def ticket_prefix(self, ctx, *, details: str):
        await self._submit(ctx, details)

    @app_commands.command(name="tickets", description="Owner: list recent support tickets.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def tickets_slash(self, interaction: discord.Interaction, status: str = "open"):
        await interaction.response.defer(ephemeral=True)
        if not await self._is_owner(interaction.user):
            await self._respond(interaction, "This command is restricted to the bot owner.")
            return
        tickets = self.bot.db.list_support_tickets(status.lower() if status.lower() in {"open", "closed", "all"} else "open")
        lines = ["**Support Tickets**"]
        lines.extend(
            f"- `{ticket['ticket_id']}` [{ticket['status']}] {ticket.get('user_name')} - {ticket.get('command_name') or 'general'}"
            for ticket in tickets
        )
        await self._respond(interaction, "\n".join(lines) if tickets else "No matching tickets.")

    @commands.command(name="tickets")
    @commands.is_owner()
    async def tickets_prefix(self, ctx, status: str = "open"):
        tickets = self.bot.db.list_support_tickets(status.lower() if status.lower() in {"open", "closed", "all"} else "open")
        lines = ["**Support Tickets**"]
        lines.extend(f"- `{t['ticket_id']}` [{t['status']}] {t.get('user_name')} - {t.get('command_name') or 'general'}" for t in tickets)
        await ctx.send("\n".join(lines) if tickets else "No matching tickets.")

    @app_commands.command(name="ticketview", description="Owner: view a support ticket conversation.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def ticketview_slash(self, interaction: discord.Interaction, ticket_id: str):
        await interaction.response.defer(ephemeral=True)
        if not await self._is_owner(interaction.user):
            await self._respond(interaction, "This command is restricted to the bot owner.")
            return
        ticket = self.bot.db.get_support_ticket(ticket_id)
        if not ticket:
            await self._respond(interaction, f"Ticket `{ticket_id}` was not found.")
            return
        await interaction.followup.send(
            self._render_ticket(ticket),
            view=TicketOwnerView(self, ticket_id),
            ephemeral=True,
        )

    @commands.command(name="ticketview")
    @commands.is_owner()
    async def ticketview_prefix(self, ctx, ticket_id: str):
        ticket = self.bot.db.get_support_ticket(ticket_id)
        await ctx.send(
            self._render_ticket(ticket) if ticket else f"Ticket `{ticket_id}` was not found.",
            view=TicketOwnerView(self, ticket_id) if ticket else None,
        )

    @app_commands.command(name="ticketreply", description="Owner: reply to a support ticket.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def ticketreply_slash(self, interaction: discord.Interaction, ticket_id: str, message: str):
        await self._owner_reply(interaction, ticket_id, message)

    @commands.command(name="ticketreply")
    @commands.is_owner()
    async def ticketreply_prefix(self, ctx, ticket_id: str, *, message: str):
        await self._owner_reply(ctx, ticket_id, message)

    @app_commands.command(name="ticketclose", description="Owner: reply to and close a support ticket.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def ticketclose_slash(self, interaction: discord.Interaction, ticket_id: str, message: str = "This issue has been fixed."):
        await self._owner_reply(interaction, ticket_id, message, close=True)

    @commands.command(name="ticketclose")
    @commands.is_owner()
    async def ticketclose_prefix(self, ctx, ticket_id: str, *, message: str = "This issue has been fixed."):
        await self._owner_reply(ctx, ticket_id, message, close=True)

    def _render_errors(self):
        errors = self.bot.db.list_runtime_errors(10)
        if not errors:
            return "No persisted runtime errors."
        lines = ["**Recent Runtime Errors**"]
        for item in errors:
            location = f"{item.get('guild_id') or 'DM'}/{item.get('channel_id') or '-'}"
            error = " ".join(str(item.get("error") or "").split())[:220]
            lines.append(
                f"- `{item['id']}` {item['created_at']} **{item.get('source')}** "
                f"`{item.get('command_name') or '-'}` at `{location}`: {error}"
            )
        return "\n".join(lines)[:1950]

    @app_commands.command(name="errors", description="Owner: show recently persisted runtime errors.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def errors_slash(self, interaction: discord.Interaction):
        if not await self._is_owner(interaction.user):
            await interaction.response.send_message("This command is restricted to the bot owner.", ephemeral=True)
            return
        await interaction.response.send_message(self._render_errors(), ephemeral=True)

    @commands.command(name="errors")
    @commands.is_owner()
    async def errors_prefix(self, ctx):
        await ctx.send(self._render_errors())


async def setup(bot):
    await bot.add_cog(TicketCog(bot))

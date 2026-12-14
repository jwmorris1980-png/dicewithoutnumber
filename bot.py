import discord
from discord import app_commands
from discord.ext import commands
import os
import logging
import datetime
import asyncio
import json
import copy
import re
from collections import deque
from pathlib import Path
from services.database import DatabaseService
from services.web_service import WebService
from services.localization_service import LocalizationService
from services.dice_service import DiceService
from services.secret_loader import load_project_env
from services.roll_shortcuts import handle_roll_shortcut

# Initialize Localization
localizer = LocalizationService()

class MyTranslator(app_commands.Translator):
    async def translate(self, string, locale, context):
        # Only translate if it looks like a localization key (contains dot, NO spaces)
        if "." not in string.message or " " in string.message:
            return None
        return localizer.translate(string.message, locale.value[:2])

# Configure logging. force=True: an imported module (ai_service) calls basicConfig
# first, which otherwise turns this call into a no-op and leaves bot_new.log empty.
import logging.handlers
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
    handlers=[
        logging.handlers.RotatingFileHandler("bot_new.log", maxBytes=5_000_000, backupCount=3, encoding='utf-8'),
        logging.StreamHandler()
    ],
    force=True,
)
logger = logging.getLogger('discord')

# Load environment variables from the private secrets location first.
load_project_env()
TOKEN = os.getenv('DISCORD_TOKEN')
GUILD_ID = os.getenv('GUILD_ID')
# When set, all slash commands are synced ONLY to this guild (instant).
# Leave blank to sync globally (production).
TEST_GUILD_ID = os.getenv('TEST_GUILD_ID')
BOT_HEALTH_FILE = Path(os.getenv('BOT_HEALTH_FILE', '/tmp/dicewithoutnumber-bot-health.json'))

class WithoutNumberBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(
            command_prefix=('!', '?', '/'), 
            intents=intents,
            help_command=None,
            case_insensitive=True
        )
        self.start_time = datetime.datetime.now()
        self.db = DatabaseService()
        self.web_service = WebService(self)
        self.localizer = localizer
        self.dice_service = DiceService()
        
        # Configure command tree for modern Discord "App Launcher" (Activities) compatibility
        self.tree.allowed_contexts = discord.app_commands.AppCommandContext(
            guild=True, 
            dm_channel=True, 
            private_channel=True
        )
        self.tree.integration_types = discord.app_commands.AppInstallationType(
            guild=True, 
            user=True # Enables "User Installable" apps
        )

        # Add tree error handler
        self.tree.on_error = self.on_tree_error
        self.tree.interaction_check = self._feature_interaction_check
        self._health_writer_task = None
        self.command_traces = deque(maxlen=200)

    @staticmethod
    def _safe_trace_value(value):
        value = str(value)
        return value[:160] + ("…" if len(value) > 160 else "")

    def _record_command_trace(self, *, source, name, user, guild_id, channel_id, options=None, error=None):
        """Keep a small, structured diagnostic trail without recording secrets or ticket text."""
        sensitive = {"token", "password", "secret", "key", "content", "description", "body", "url"}
        safe_options = {
            str(key): "[redacted]" if str(key).lower() in sensitive else self._safe_trace_value(value)
            for key, value in (options or {}).items()
        }
        trace = {
            "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "source": source,
            "command": name,
            "user_id": getattr(user, "id", None),
            "guild_id": guild_id,
            "channel_id": channel_id,
            "options": safe_options,
        }
        if error:
            trace["error"] = self._safe_trace_value(error)
        self.command_traces.append(trace)
        logger.info("Command trace: %s", json.dumps(trace, ensure_ascii=False))
        return trace

    async def _write_health_loop(self):
        """Expose gateway readiness to the independent Oracle watchdog."""
        while not self.is_closed():
            payload = {
                "updated_at": int(datetime.datetime.now().timestamp()),
                "ready": self.is_ready(),
                "latency": self.latency,
                "usage_analytics": getattr(self.get_cog("UsageCog"), "status", "unavailable"),
            }
            try:
                temp_path = BOT_HEALTH_FILE.with_suffix(".tmp")
                temp_path.write_text(json.dumps(payload), encoding="utf-8")
                temp_path.replace(BOT_HEALTH_FILE)
            except OSError as exc:
                logger.warning(f"Could not write bot health file: {exc}")
            await asyncio.sleep(20)

    async def sync_identity(self):
        """Update bot nickname in all guilds and sync global username."""
        if not self.user:
            logger.info("Skipping identity sync: Bot user not logged in.")
            return

        logger.info("Sync Identity triggered")
        try:
            settings = self.web_service.settings
            global_name = settings.get('global', {}).get('app_name', 'DICEwithoutNumber')
            servers_settings = settings.get('servers', {})
            
            # 1. Sync Global Username (limited to 2 changes per hour)
            if self.user.name != global_name:
                try:
                    logger.info(f"Syncing global username from {self.user.name} to {global_name}")
                    await self.user.edit(username=global_name)
                    logger.info(f"Updated Global Discord username to: {global_name}")
                except Exception as e:
                    logger.warning(f"Failed to update global username (likely rate limited or restricted): {e}")

            # 2. Sync Server Nicknames for ALL guilds
            for guild in self.guilds:
                guild_id_str = str(guild.id)
                # Determine target name for this guild (Server Specific -> Global Default)
                target_name = global_name
                if guild_id_str in servers_settings and 'app_name' in servers_settings[guild_id_str]:
                    target_name = servers_settings[guild_id_str]['app_name']
                
                # Trim to 32 chars
                if len(target_name) > 32:
                    target_name = target_name[:29] + "..."
                
                try:
                    # Get or fetch bot member
                    me = guild.get_member(self.user.id)
                    if not me:
                        me = await guild.fetch_member(self.user.id)
                    
                    if me and me.nick != target_name:
                        logger.info(f"Updating nickname in {guild.name} to: {target_name}")
                        await me.edit(nick=target_name)
                except Exception as e:
                    logger.error(f"Failed to sync identity in {guild.name}: {e}")
        except Exception as e:
            logger.error(f"Failed to sync identity: {e}", exc_info=True)

    async def on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        self.dispatch("usage_slash_error", interaction, error)
        logger.error(f"Slash command error: {error}", exc_info=True)
        self.db.log_runtime_error(
            "slash_command",
            str(error),
            command_name=interaction.command.name if interaction.command else "unknown",
            user_id=interaction.user.id,
            user_name=str(interaction.user),
            guild_id=interaction.guild_id,
            channel_id=getattr(interaction.channel, "id", None),
        )
        # Tell the user something went wrong instead of leaving "is thinking..." forever.
        try:
            if interaction.response.is_done():
                await interaction.followup.send(f"Sorry, that command failed: `{error}`", ephemeral=True)
            else:
                await interaction.response.send_message(f"Sorry, that command failed: `{error}`", ephemeral=True)
        except Exception:
            pass

    async def _feature_interaction_check(self, interaction: discord.Interaction) -> bool:
        features = self.get_cog("FeaturesCog")
        if not features or not features.is_user_muted(interaction.user.id):
            return True
        command_name = (interaction.data or {}).get("name")
        if command_name == "features":
            return True
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "The bot is currently ignoring you. Use `/features on bot` to turn it back on.",
                ephemeral=True,
            )
        return False
        
        # 1. Alert Log Channel
        await self.send_alert(f"❌ **Slash Command Error: {interaction.command.name if interaction.command else 'Unknown'}**\nUser: {interaction.user}\nError: `{error}`")
        
        # Alert the owner only for failures that need a code or service fix.
        is_user_error = isinstance(
            error,
            (app_commands.CheckFailure, app_commands.CommandNotFound, app_commands.TransformerError),
        )
        
        if not is_user_error:
            issue_label = "Feature Issue"
            await self.alert_owner(f"🚨 **{issue_label}!**\nCommand: `/{interaction.command.name if interaction.command else 'Unknown'}`\nUser: `{interaction.user}`\nError: `{error}`")

        try:
            if not interaction.response.is_done():
                await interaction.response.send_message(f"An error occurred: `{error}`", ephemeral=True)
            else:
                await interaction.followup.send(f"An error occurred: `{error}`", ephemeral=True)
        except:
            pass

    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type == discord.InteractionType.application_command:
            command_path = self._interaction_command_path(interaction)
            options = self._interaction_option_map(interaction)
            self._record_command_trace(
                source="slash",
                name=f"/{command_path}",
                user=interaction.user,
                guild_id=interaction.guild_id,
                channel_id=getattr(interaction.channel, "id", None),
                options=options,
            )
            logger.info(
                f"Interaction: /{command_path} from {interaction.user} (ID: {interaction.user.id})"
            )
            if self._is_dice_interaction(interaction):
                logger.info(
                    "Dice interaction: /%s expression=%r modifier=%r multiplier=%r",
                    command_path,
                    options.get("expression"),
                    options.get("modifier"),
                    options.get("multiplier"),
                )
                asyncio.create_task(self._dice_interaction_watchdog(interaction))

    def _interaction_command_path(self, interaction: discord.Interaction) -> str:
        data = interaction.data or {}
        name = data.get("name") or (interaction.command.name if interaction.command else "unknown")
        return name

    def _is_dice_interaction(self, interaction: discord.Interaction) -> bool:
        data = interaction.data or {}
        return data.get("name") in {"roll", "gmroll", "multiroll", "skill", "attack"}

    @staticmethod
    def _interaction_option_map(interaction: discord.Interaction) -> dict:
        """Flatten top-level slash-command options without logging free-form comments."""
        data = interaction.data or {}
        return {
            option["name"]: option.get("value")
            for option in data.get("options") or []
            if isinstance(option, dict) and "name" in option
        }

    async def _dice_interaction_watchdog(self, interaction: discord.Interaction):
        """Fallback for dice slash commands if the main response path stalls."""
        try:
            await asyncio.sleep(2.0)
            if interaction.response.is_done():
                return

            dice_cog = self.get_cog("DiceCog")
            if not dice_cog:
                await interaction.response.send_message(
                    "Dice system is temporarily unavailable.",
                    ephemeral=True,
                )
                return

            data = interaction.data or {}
            name = data.get("name")
            option_map = self._interaction_option_map(interaction)

            if name == "roll":
                expression = option_map.get("expression")
                comment = option_map.get("comment")
                multiplier = int(option_map.get("multiplier") or 1)
                modifier = int(option_map.get("modifier") or 0)
                if not expression:
                    await interaction.response.send_message("Missing dice expression.", ephemeral=True)
                    return
                await interaction.response.defer()
                await dice_cog._perform_roll(interaction, expression, comment, multiplier, modifier=modifier)
                logger.warning(f"Recovered stalled /roll for {interaction.user} (modifier={modifier})")
                return

            if name == "gmroll":
                expression = option_map.get("expression")
                comment = option_map.get("comment")
                multiplier = int(option_map.get("multiplier") or 1)
                if not expression:
                    await interaction.response.send_message("Missing dice expression.", ephemeral=True)
                    return
                await interaction.response.defer(ephemeral=True)
                await dice_cog._perform_roll(interaction, expression, comment, multiplier, is_hidden=True)
                logger.warning(f"Recovered stalled /gmroll for {interaction.user}")
                return

            if name == "multiroll":
                times = int(option_map.get("times") or 0)
                expression = option_map.get("expression")
                comment = option_map.get("comment")
                if not times or not expression:
                    await interaction.response.send_message("Missing multiroll inputs.", ephemeral=True)
                    return
                await interaction.response.defer()
                await dice_cog._perform_roll(interaction, expression, comment, times)
                logger.warning(f"Recovered stalled /multiroll for {interaction.user}")
                return
        except Exception as e:
            logger.error(f"Dice watchdog failed: {e}", exc_info=True)
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message(f"An error occurred: `{e}`", ephemeral=True)
            except Exception:
                pass

    async def setup_hook(self):
        self._health_writer_task = asyncio.create_task(self._write_health_loop())
        # Initial identity sync in background so it doesn't block web service
        asyncio.create_task(self.sync_identity())
        
        # Load extensions/cogs here
        cogs = [
            'cogs.dice', 'cogs.compendium', 'cogs.chargen', 'cogs.sheets',
            'cogs.help', 'cogs.tracker', 'cogs.rules_specific', 'cogs.sandbox',
            'cogs.faction', 'cogs.party', 'cogs.campaign', 'cogs.wizard',
            'cogs.maintenance', 'cogs.ships', 'cogs.intro', 'cogs.storyteller',
            'cogs.character_panel_trial',
            'cogs.map_commands', 'cogs.asset_library', 'cogs.channel_mgmt', 'cogs.polls',
            'cogs.voice_access', 'cogs.tickets', 'cogs.accessibility', 'cogs.features', 'cogs.assistant',
            'cogs.gm_mode', 'cogs.character_journal', 'cogs.usage', 'cogs.gridmap'
        ]
        for cog in cogs:
            try:
                await self.load_extension(cog)
                logger.info(f"Loaded extension: {cog}")
            except Exception as e:
                logger.error(f"Failed to load extension {cog}: {e}", exc_info=True)
        
        # Set the translator
        await self.tree.set_translator(MyTranslator())

        # Test-guild sync is safe and instant. Never bulk-sync global commands
        # during startup because Discord Entry Point commands require the
        # dedicated scripts/sync_global_safe.py workflow.
        if TEST_GUILD_ID:
            test_guild = discord.Object(id=int(TEST_GUILD_ID))
            self.tree.copy_global_to(guild=test_guild)
            synced = await self.tree.sync(guild=test_guild)
            logger.info(
                f"TEST MODE: synced {len(synced)} slash commands to guild {TEST_GUILD_ID} only. "
                f"Global commands unchanged. Set TEST_GUILD_ID= to go live."
            )
        else:
            logger.info("Production mode: skipping startup command sync; use sync_global_safe.py.")

        # Start the web service
        try:
            await self.web_service.start()
            logger.info("Web service started on port 8080!")
        except Exception as e:
            logger.error(f"Failed to start web service: {e}")

    # --- Reaction Role Listeners ---
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        """Assign role when reaction is added."""
        if payload.member and payload.member.bot:
            return

        role_id = self.db.get_reaction_role(payload.message_id, str(payload.emoji))
        if role_id:
            logger.info(f"Reaction Role Triggered: Msg {payload.message_id}, Emoji {payload.emoji}, Role {role_id}")
            guild = self.get_guild(payload.guild_id)
            if not guild: return
            
            role = guild.get_role(int(role_id))
            if role:
                try:
                    await payload.member.add_roles(role, reason="Reaction Role assignment")
                    logger.info(f"Successfully added role {role.name} to {payload.member.name}")
                except discord.Forbidden:
                    logger.warning(f"Error: Missing permissions to add role {role.name} in {guild.name}")
                except Exception as e:
                    logger.error(f"Failed to add reaction role: {e}")

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        """Remove role when reaction is removed."""
        role_id = self.db.get_reaction_role(payload.message_id, str(payload.emoji))
        if role_id:
            guild = self.get_guild(payload.guild_id)
            if not guild: return
            
            role = guild.get_role(int(role_id))
            member = guild.get_member(payload.user_id)
            
            if role and member:
                try:
                    await member.remove_roles(role, reason="Reaction Role removal")
                except discord.Forbidden:
                    logger.warning(f"Error: Missing permissions to remove role {role.name} in {guild.name}")
    async def close(self):
        if self._health_writer_task:
            self._health_writer_task.cancel()
        await self.web_service.stop()
        await super().close()

    async def on_ready(self):
        logger.info(f'Logged in as {self.user.name} (ID: {self.user.id})')
        logger.info('------')
        logger.info('Registered Slash Commands:')
        for cmd in self.tree.get_commands():
            logger.info(f"/{cmd.name} - {cmd.description}")
        logger.info('------')

    async def on_error(self, event, *args, **kwargs):
        logger.error(f"Error in event {event}:", exc_info=True)
        self.db.log_runtime_error("event", f"{event}: {args}")
        await self.send_alert(f"⚠️ **System Error in {event}**\n```python\n{args}\n```")

    async def on_command_error(self, ctx, error):
        self._record_command_trace(
            source="prefix-error",
            name=f"!{getattr(ctx.command, 'qualified_name', 'unknown')}",
            user=ctx.author,
            guild_id=getattr(ctx.guild, "id", None),
            channel_id=getattr(ctx.channel, "id", None),
            error=error,
        )
        if isinstance(error, commands.CommandNotFound):
            return
        
        logger.error(f"Command error: {error}", exc_info=True)
        self.db.log_runtime_error(
            "prefix_command",
            str(error),
            command_name=str(ctx.command or ctx.invoked_with or "unknown"),
            user_id=ctx.author.id,
            user_name=str(ctx.author),
            guild_id=getattr(ctx.guild, "id", None),
            channel_id=getattr(ctx.channel, "id", None),
        )
        await self.send_alert(f"❌ **Command Error: {ctx.command}**\nUser: {ctx.author}\nError: `{error}`")
        
        # Alert the owner only for failures that need a code or service fix.
        is_user_error = isinstance(error, (commands.CheckFailure, commands.UserInputError))
        
        if not is_user_error:
             issue_label = "Feature Issue"
             await self.alert_owner(f"🚨 **{issue_label}!**\nCommand: `!{ctx.command}`\nUser: `{ctx.author}`\nError: `{error}`")

        if ctx.command:
            await ctx.send(f"An error occurred: `{error}`")

    async def alert_owner(self, message):
        """Send a DM directly to the bot owner."""
        try:
            if not hasattr(self, 'owner_id_cache'):
                app = await self.application_info()
                self.owner_id_cache = app.owner.id
            
            owner = self.get_user(self.owner_id_cache) or await self.fetch_user(self.owner_id_cache)
            if owner:
                await owner.send(message)
        except Exception as e:
            logger.error(f"Failed to alert owner: {e}")

    async def send_alert(self, message):
        log_channel_id = os.getenv("LOG_CHANNEL_ID")
        if not log_channel_id or not log_channel_id.isdigit():
            return
            
        channel = self.get_channel(int(log_channel_id))
        if channel:
            try:
                await channel.send(message)
            except:
                pass

    async def on_message(self, message: discord.Message):
        # Ignore messages from the bot itself
        if message.author == self.user:
            return
            
        # Ignore regular bots to prevent loops, but ALLOW webhooks (Tupperbox)
        if message.author.bot and not message.webhook_id:
            return

        features = self.get_cog("FeaturesCog")
        if features and features.is_user_muted(message.author.id):
            if await features.handle_message(message):
                return
            content = " ".join(str(message.content or "").lower().strip().split())
            if content not in {"!features on bot", "/features on bot", "features on bot"}:
                return

        if await self._handle_character_sheet_drop(message):
            return

        if await handle_roll_shortcut(self, message):
            return

        logger.info(
            f"on_message: guild={getattr(message.guild, 'id', 'dm')} "
            f"channel={getattr(message.channel, 'id', 'unknown')} "
            f"author={message.author.id} content={message.content[:120]!r}"
        )

        # Debug log for prefix detection
        if message.content.startswith(self.command_prefix):
            logger.info(f"Command detected: {message.content} from {message.author}")
            command_text = message.content.lstrip("!/?").strip()
            command_name, _, args = command_text.partition(" ")
            options = {"args": args} if command_name.lower() not in {"ticket", "import", "importjson"} else {"args": "[redacted]"}
            self._record_command_trace(
                source="prefix",
                name=f"!{command_name.lower() or 'unknown'}",
                user=message.author,
                guild_id=getattr(message.guild, "id", None),
                channel_id=getattr(message.channel, "id", None),
                options=options,
            )

        if message.content and message.content.lower().startswith("!debugroll"):
            await self._handle_debug_roll(message)
            return

        if message.content and message.content.lower().startswith("!debugping"):
            await self._handle_debug_ping(message)
            return

        if message.content and message.content.lower().startswith("!debugperm"):
            await self._handle_debug_perm(message)
            return

        if message.content:
            gm_mode = self.get_cog("GameMasterModeCog")
            if gm_mode and not message.content.startswith(self.command_prefix):
                if await gm_mode.handle_message(message):
                    return

            first_token = message.content.strip().split(maxsplit=1)[0].lower()
            if first_token in {"!help", "!wnhelp"}:
                # Route through the HelpCog so the embed+button menu is used
                help_cog = self.get_cog("HelpCog")
                if help_cog:
                    try:
                        await help_cog._send_help(message)
                    except Exception as e:
                        logger.warning(f"Direct help send failed: {e}")
                        await message.channel.send(
                            "Use `/help` for the full command menu, or `!roll`, `!sheet`, `!importsheet`, `!tracker`."
                        )
                return

            if not message.content.startswith(self.command_prefix):
                handled = await self._handle_natural_voice_command(message)
                if handled:
                    return

            if message.content.startswith("!"):
                sheet_cog = self.get_cog("CharacterSheetCog")
                if sheet_cog and await sheet_cog.handle_quick_character_switch(message):
                    return

        if message.content.startswith(self.command_prefix):
            await self.process_commands(message)
        elif self.user.mentioned_in(message):
            logger.info(f"Mention detected: {message.content} from {message.author}")

        # Social Map: Sync regular messages to DB for the web map
        if message.guild:
            author_name = message.author.display_name
            # If it's a webhook (Tupperbox), try to get the original author name if possible, 
            # or just use the display name which is usually the character name.
            logger.debug(f"Saving chat message from {author_name} in {message.channel.name}")
            self.db.save_chat_message(message.guild.id, message.channel.id, author_name, message.content)

    async def _handle_natural_voice_command(self, message: discord.Message) -> bool:
        """Handle clean speech-to-text commands typed directly into Discord."""
        try:
            features = self.get_cog("FeaturesCog")
            if features and await features.handle_message(message):
                return True

            asset_library = self.get_cog("AssetLibraryCog")
            if asset_library and await asset_library.handle_message(message):
                return True

            if (not features or features.is_enabled("sheets", message)) and await self._handle_character_sheet_drop(message):
                return True

            if features and not features.is_enabled("voice", message):
                return False

            spoken_shortcuts = {
                "show my sheet": "!sheet",
                "show character sheet": "!sheet",
                "show map": "!map",
                "open map": "!map",
                "show commands": "!help",
                "open menu": "!menu",
                "game master mode": "!gmmode",
                "start game master mode": "!gmmode",
                "start gm mode": "!gmmode",
            }
            shortcut = spoken_shortcuts.get(" ".join(message.content.strip().lower().split()))
            if shortcut:
                command_message = copy.copy(message)
                command_message.content = shortcut
                usage = self.get_cog("UsageCog")
                if usage:
                    usage.exclude_message(message.id)
                await self.process_commands(command_message)
                return True

            catchup_count = self._parse_catchup_request(message.content)
            if catchup_count is not None:
                await self.send_catchup(message, catchup_count)
                return True

            channel_query = self._parse_channel_find_request(message.content)
            if channel_query is not None:
                await self.send_channel_finder(message, channel_query)
                return True

            normalized, _ = self.web_service._normalize_voice_roll_message(message.content)
            if normalized != message.content and normalized.startswith(("!roll ", "!gmroll ", "!multiroll ", "!attack ", "!skill ")):
                command, expr = normalized[1:].split(" ", 1)
                roll_response = self.web_service._build_voice_roll_response(
                    command.lower(),
                    expr.strip(),
                    self.dice_service,
                    message.author.display_name,
                )
                if roll_response:
                    await message.channel.send(
                        f"Interpreted as `{normalized}`\n{roll_response}",
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    return True

            assistant = self.get_cog("AssistantCog")
            if assistant and await assistant.handle_message(message):
                return True

            # Only the focused voice parsers above may run without ! or /.  Do
            # not treat ordinary conversation as an arbitrary bot command.
            return False
        except Exception as e:
            logger.error(f"Natural voice command failed: {e}", exc_info=True)
            try:
                await message.channel.send(f"Error reading voice command: `{e}`")
            except Exception:
                pass
            return True

    async def _handle_character_sheet_drop(self, message: discord.Message) -> bool:
        from services.sheet_drop import handle_sheet_drop
        return await handle_sheet_drop(self, message)

    async def _handle_bare_command(self, message: discord.Message) -> bool:
        """Legacy hook retained so old callers cannot reinterpret chat as commands."""
        return False

    def _parse_catchup_request(self, content: str) -> int | None:
        text = " ".join(str(content).strip().lower().split())
        word_numbers = {
            "one": 1,
            "two": 2,
            "three": 3,
            "four": 4,
            "five": 5,
            "six": 6,
            "seven": 7,
            "eight": 8,
            "nine": 9,
            "ten": 10,
            "fifteen": 15,
            "twenty": 20,
        }
        if text in {"catch up", "catchup", "read last", "what did i miss"}:
            return 10
        prefixes = ("catch up ", "catchup ", "read last ")
        if not text.startswith(prefixes):
            return None
        last = text.split()[-1]
        if last.isdigit():
            return max(1, min(int(last), 20))
        if last in word_numbers:
            return word_numbers[last]
        return None

    def _parse_channel_find_request(self, content: str) -> str | None:
        text = " ".join(str(content).strip().lower().split())
        for prefix in ("find channel ", "open channel ", "show channel ", "channel "):
            if text.startswith(prefix):
                return text[len(prefix):].strip()
        if text in {"find channel", "show channels", "channel list", "channels"}:
            return ""
        return None

    async def send_channel_finder(self, target, query: str = ""):
        is_interaction = isinstance(target, discord.Interaction)
        guild = target.guild
        if not guild:
            response = "Channel finder only works inside a server."
            if is_interaction:
                await target.response.send_message(response, ephemeral=True)
            else:
                await target.channel.send(response)
            return

        query = (query or "").strip().lower()
        channels = [
            c for c in guild.text_channels
            if c.permissions_for(guild.me).view_channel
        ]
        if query:
            channels = [
                c for c in channels
                if query in c.name.lower() or query in (c.category.name.lower() if c.category else "")
            ]

        channels = sorted(channels, key=lambda c: ((c.category.name if c.category else ""), c.position))[:20]
        if not channels:
            response = f"No visible text channels matched `{query}`."
        else:
            title = f"Channels matching `{query}`:" if query else "Visible text channels:"
            lines = [title]
            for channel in channels:
                category = f"{channel.category.name} / " if channel.category else ""
                lines.append(f"- {category}{channel.mention}")
            response = "\n".join(lines)

        if is_interaction:
            await target.response.send_message(response, ephemeral=True)
        else:
            await target.channel.send(response)

    async def send_catchup(self, target, count: int = 10):
        count = max(1, min(int(count or 10), 20))
        is_interaction = isinstance(target, discord.Interaction)
        channel = target.channel
        requester = target.user if is_interaction else target.author
        skip_id = None if is_interaction else target.id

        try:
            messages = []
            async for item in channel.history(limit=count + 8, oldest_first=False):
                if item.id == skip_id:
                    continue
                if item.author.bot and item.author == self.user:
                    continue
                content = item.clean_content.strip()
                if not content and item.attachments:
                    content = "[attachment]"
                if not content:
                    continue
                messages.append(item)
                if len(messages) >= count:
                    break

            if not messages:
                response = "I could not find recent readable messages in this channel."
            else:
                lines = [f"Recent messages for {requester.display_name}:"]
                for item in reversed(messages):
                    content = item.clean_content.strip() or "[attachment]"
                    content = content.replace("\n", " ")
                    if len(content) > 180:
                        content = content[:177] + "..."
                    lines.append(f"- {item.author.display_name}: {content}")
                response = "\n".join(lines)
                if len(response) > 1900:
                    response = response[:1897] + "..."

            if is_interaction:
                await target.response.send_message(response, ephemeral=True)
            else:
                await channel.send(response)
        except Exception as e:
            logger.error(f"Catchup failed: {e}", exc_info=True)
            response = f"I could not read recent messages here: `{e}`"
            if is_interaction:
                await target.response.send_message(response, ephemeral=True)
            else:
                await channel.send(response)

    async def _handle_debug_ping(self, message: discord.Message):
        """Tiny channel ping to verify the message event is reaching the bot."""
        reply = (
            f"✅ debug ping received in #{getattr(message.channel, 'name', 'unknown')} "
            f"from {message.author.display_name}"
        )
        try:
            await message.channel.send(reply)
        except Exception as e:
            logger.warning(f"Debug ping channel send failed: {e}")
            try:
                await message.author.send(reply)
            except Exception as dm_error:
                logger.warning(f"Debug ping DM fallback failed: {dm_error}")

    async def _handle_debug_roll(self, message: discord.Message):
        """Direct, command-router-free diagnostic for roll parsing and Discord send behavior."""
        try:
            if not hasattr(self, "owner_id_cache"):
                app = await self.application_info()
                self.owner_id_cache = app.owner.id

            if message.author.id != self.owner_id_cache:
                await message.channel.send("❌ `!debugroll` is owner-only.")
                return

            expression = message.content.split(maxsplit=1)[1].strip() if len(message.content.split(maxsplit=1)) > 1 else ""
            dice_cog = self.get_cog("DiceCog")
            parse_total = parse_details = parse_error = None
            repeats = 1
            end_idx = 0
            if expression:
                parse_total, parse_details, parse_error, repeats, end_idx = self.dice_service.parse_and_roll(expression)

            payload = {
                "command": "!debugroll",
                "author": f"{message.author} ({message.author.id})",
                "guild": f"{getattr(message.guild, 'name', 'DM')} ({getattr(message.guild, 'id', 'dm')})",
                "channel": f"#{getattr(message.channel, 'name', 'unknown')} ({message.channel.id})",
                "bot_ready": self.is_ready(),
                "dice_cog_loaded": bool(dice_cog),
                "command_prefix": str(self.command_prefix),
                "expression": expression,
                "parse_total": parse_total,
                "parse_details": parse_details,
                "parse_error": parse_error,
                "parse_repeats": repeats,
                "parse_end_index": end_idx,
            }
            logger.info(f"Debug roll payload: {json.dumps(payload, ensure_ascii=False)}")
            rendered = f"```json\n{json.dumps(payload, indent=2, ensure_ascii=False)}\n```"
            try:
                await message.channel.send(rendered)
            except Exception as e:
                logger.warning(f"Debug roll channel send failed: {e}")
                try:
                    await message.author.send(rendered)
                except Exception as dm_error:
                    logger.warning(f"Debug roll DM fallback failed: {dm_error}")
        except Exception as e:
            logger.error(f"Debug roll failed: {e}", exc_info=True)
            try:
                await message.channel.send(f"❌ Debug roll failed: `{e}`")
            except Exception:
                pass

    async def _handle_debug_perm(self, message: discord.Message):
        """Show the bot's actual permissions in the current channel."""
        try:
            if not message.guild:
                await message.channel.send("❌ `!debugperm` only works in a server.")
                return

            guild = message.guild
            me = guild.me or guild.get_member(self.user.id)
            if not me:
                me = await guild.fetch_member(self.user.id)

            bot_perms = message.channel.permissions_for(me)
            user_perms = message.channel.permissions_for(message.author)

            relevant = [
                "view_channel",
                "send_messages",
                "read_message_history",
                "use_application_commands",
                "send_messages_in_threads",
            ]

            def pack(perms):
                return {
                    name: getattr(perms, name, None)
                    for name in relevant
                }

            payload = {
                "guild": f"{guild.name} ({guild.id})",
                "channel": f"#{getattr(message.channel, 'name', 'unknown')} ({message.channel.id})",
                "channel_type": str(getattr(message.channel, 'type', 'unknown')),
                "author": f"{message.author} ({message.author.id})",
                "bot_member_found": bool(me),
                "bot_permissions": pack(bot_perms),
                "user_permissions": pack(user_perms),
                "bot_can_reply": bool(bot_perms.view_channel and bot_perms.send_messages),
                "bot_can_use_slash": bool(bot_perms.view_channel and bot_perms.use_application_commands),
                "bot_can_read_history": bool(bot_perms.read_message_history),
                "bot_can_thread_reply": bool(bot_perms.send_messages_in_threads),
            }
            logger.info(f"Debug perm payload: {json.dumps(payload, ensure_ascii=False)}")
            rendered = f"```json\n{json.dumps(payload, indent=2, ensure_ascii=False)}\n```"
            try:
                await message.channel.send(rendered)
            except Exception as e:
                logger.warning(f"Debug perm channel send failed: {e}")
                try:
                    await message.author.send(rendered)
                except Exception as dm_error:
                    logger.warning(f"Debug perm DM fallback failed: {dm_error}")
        except Exception as e:
            logger.error(f"Debug perm failed: {e}", exc_info=True)
            try:
                await message.channel.send(f"❌ Debug perm failed: `{e}`")
            except Exception:
                pass

if __name__ == '__main__':
    if not TOKEN or TOKEN == "your_token_here":
        print("Please configure your DISCORD_TOKEN in your private env file.")
        exit(1)
        
    bot = WithoutNumberBot()

    # Global language commands for bot.py
    # Discord limits choices to 25
    LANG_CHOICES = [
        app_commands.Choice(name="English", value="en"), app_commands.Choice(name="Français", value="fr"),
        app_commands.Choice(name="Español", value="es"), app_commands.Choice(name="Deutsch", value="de"),
        app_commands.Choice(name="Português", value="pt"), app_commands.Choice(name="Italiano", value="it"),
        app_commands.Choice(name="Nederlands", value="nl"), app_commands.Choice(name="Polski", value="pl"),
        app_commands.Choice(name="Русский", value="ru"), app_commands.Choice(name="Svenska", value="sv"),
        app_commands.Choice(name="日本語", value="ja"), app_commands.Choice(name="한국어", value="ko"),
        app_commands.Choice(name="中文", value="zh"), app_commands.Choice(name="Dansk", value="da"),
        app_commands.Choice(name="Suomi", value="fi"), app_commands.Choice(name="Norsk", value="no"),
        app_commands.Choice(name="Türkçe", value="tr"), app_commands.Choice(name="Čeština", value="cs"),
        app_commands.Choice(name="Ελληνικά", value="el"), app_commands.Choice(name="Magyar", value="hu"),
        app_commands.Choice(name="Română", value="ro"), app_commands.Choice(name="Tiếng Việt", value="vi"),
        app_commands.Choice(name="ไทย", value="th"), app_commands.Choice(name="Українська", value="uk"),
        app_commands.Choice(name="Bahasa Indonesia", value="id")
    ]

    # These local helper slash forms were never globally published. Keep their
    # prefix equivalents without consuming the 100 global-command slots.
    @app_commands.describe(lang="Choose a language from the list")
    @app_commands.choices(lang=LANG_CHOICES)
    async def language_set_bot(interaction: discord.Interaction, lang: str):
        # Save to database
        interaction.client.db.set_setting(interaction.user.id, "language", lang)
        
        # Get localized success message
        msg = localizer.translate("commands.lang_set_success", lang, lang=lang.upper())
        await interaction.response.send_message(msg, ephemeral=True)

    @bot.command(name="language", help="Set your preferred language. Usage: !language [code] (e.g. en, fr, es, ja, zh)")
    async def language_prefix_bot(ctx, lang: str = "en"):
        lang = lang.lower()
        valid_codes = [c.value for c in LANG_CHOICES]
        if lang not in valid_codes:
            msg = localizer.translate("commands.lang_invalid", "en")
            await ctx.send(msg + f" Valid codes: {', '.join(valid_codes[:10])}...")
            return
            
        ctx.bot.db.set_setting(ctx.author.id, "language", lang)
        msg = localizer.translate("commands.lang_set_success", lang, lang=lang.upper())
        await ctx.send(msg)

    async def health_slash(interaction: discord.Interaction):
        await perform_health_check(interaction)

    @bot.command(name="health", help="Run bot diagnostics.")
    async def health_prefix(ctx):
        await perform_health_check(ctx)

    async def debugstatus_slash(interaction: discord.Interaction):
        data = interaction.data or {}
        payload = {
            "type": str(interaction.type),
            "command_name": interaction.command.name if interaction.command else None,
            "raw_name": data.get("name"),
            "guild": f"{getattr(interaction.guild, 'name', 'DM')} ({getattr(interaction.guild, 'id', 'dm')})",
            "channel": f"#{getattr(interaction.channel, 'name', 'unknown')} ({getattr(interaction.channel, 'id', 'unknown')})",
            "bot_ready": bot.is_ready(),
            "response_done": interaction.response.is_done(),
            "tree_commands": len(bot.tree.get_commands()),
        }
        logger.info(f"Debug status slash: {json.dumps(payload, ensure_ascii=False)}")
        await interaction.response.send_message(
            f"```json\n{json.dumps(payload, indent=2, ensure_ascii=False)}\n```",
            ephemeral=True,
        )

    @bot.tree.command(name="debugtrace", description="Show recent command traces (bot owner only).")
    @app_commands.describe(limit="Number of recent records (1-20)")
    async def debugtrace_slash(interaction: discord.Interaction, limit: int = 10):
        owner_id = (await bot.application_info()).owner.id
        if interaction.user.id != owner_id:
            await interaction.response.send_message("❌ This command is restricted to the bot owner.", ephemeral=True)
            return
        records = list(bot.command_traces)[-max(1, min(limit, 20)):]
        rendered = json.dumps(records, indent=2, ensure_ascii=False)
        if len(rendered) > 1900:
            rendered = rendered[-1900:]
        await interaction.response.send_message(f"```json\n{rendered}\n```", ephemeral=True)

    @app_commands.describe(text="Text to echo back")
    async def echo_slash(interaction: discord.Interaction, text: str):
        await interaction.response.send_message(text)

    @bot.command(name="echo", help="Echo text back to you. Usage: !echo hello")
    async def echo_prefix(ctx, *, text: str):
        await ctx.send(text)

    @app_commands.describe(query="Part of a channel or category name")
    async def findchannel_slash(interaction: discord.Interaction, query: str = ""):
        await interaction.client.send_channel_finder(interaction, query)

    @bot.command(name="findchannel", aliases=["channels", "channel"])
    async def findchannel_prefix(ctx, *, query: str = ""):
        await ctx.bot.send_channel_finder(ctx, query)

    async def debugperm_slash(interaction: discord.Interaction):
        if not interaction.guild or not interaction.channel:
            await interaction.response.send_message("❌ This command only works in a server channel.", ephemeral=True)
            return

        guild = interaction.guild
        me = guild.me or guild.get_member(bot.user.id if bot.user else 0)
        if not me and bot.user:
            me = await guild.fetch_member(bot.user.id)

        bot_perms = interaction.channel.permissions_for(me)
        user_perms = interaction.channel.permissions_for(interaction.user)

        relevant = [
            "view_channel",
            "send_messages",
            "read_message_history",
            "use_application_commands",
            "send_messages_in_threads",
        ]

        def pack(perms):
            return {name: getattr(perms, name, None) for name in relevant}

        payload = {
            "type": str(interaction.type),
            "guild": f"{guild.name} ({guild.id})",
            "channel": f"#{getattr(interaction.channel, 'name', 'unknown')} ({interaction.channel.id})",
            "channel_type": str(getattr(interaction.channel, 'type', 'unknown')),
            "author": f"{interaction.user} ({interaction.user.id})",
            "bot_member_found": bool(me),
            "bot_permissions": pack(bot_perms),
            "user_permissions": pack(user_perms),
            "bot_can_reply": bool(bot_perms.view_channel and bot_perms.send_messages),
            "bot_can_use_slash": bool(bot_perms.view_channel and bot_perms.use_application_commands),
            "bot_can_read_history": bool(bot_perms.read_message_history),
            "bot_can_thread_reply": bool(bot_perms.send_messages_in_threads),
        }
        rendered = f"```json\n{json.dumps(payload, indent=2, ensure_ascii=False)}\n```"
        logger.info(f"Debug perm slash: {json.dumps(payload, ensure_ascii=False)}")
        try:
            if not interaction.response.is_done():
                await interaction.response.defer(ephemeral=True)
            await interaction.followup.send(rendered, ephemeral=True)
        except Exception as e:
            logger.warning(f"Debug perm slash reply failed: {e}")
            try:
                await interaction.user.send(rendered)
            except Exception as dm_error:
                logger.warning(f"Debug perm slash DM fallback failed: {dm_error}")

    async def perform_health_check(target):
        is_int = isinstance(target, discord.Interaction)
        bot = target.client if is_int else target.bot
        owner_id = (await bot.application_info()).owner.id
        user_id = target.user.id if is_int else target.author.id
        
        if user_id != owner_id:
            msg = "❌ This command is restricted to the bot owner."
            if is_int: await target.response.send_message(msg, ephemeral=True)
            else: await target.send(msg)
            return

        # 1. DB Check
        db_ok = "🟢 OK"
        try:
            bot.db.get_user_characters(0)
        except:
            db_ok = "🔴 ERROR"
            
        # 2. Cogs Check
        loaded_cogs = list(bot.cogs.keys())
        expected = ['DiceCog', 'CharacterSheetCog', 'CompendiumCog'] # Core ones
        missing = [c for c in expected if c not in loaded_cogs]
        cogs_ok = "🟢 All Core Loaded" if not missing else f"🔴 Missing: {', '.join(missing)}"
        
        embed = discord.Embed(title="🏥 Bot Health Diagnostic", color=discord.Color.blue())
        embed.add_field(name="Database", value=db_ok, inline=True)
        embed.add_field(name="Core Cogs", value=cogs_ok, inline=True)
        embed.add_field(name="Guilds", value=str(len(bot.guilds)), inline=True)
        embed.add_field(name="Uptime", value=str(datetime.datetime.now() - bot.start_time).split('.')[0], inline=True)
        
        owner_id = (await bot.application_info()).owner.id
        user_id = target.user.id if is_int else target.author.id
        
        # Hide sensitive info if not owner
        if user_id == owner_id:
            embed.add_field(name="Log Level", value=logging.getLevelName(logger.level), inline=True)
            embed.set_footer(text="Diagnostic run by Owner")
        else:
            embed.set_footer(text="Basic Health Check")

        send = target.response.send_message if is_int else target.send
        await send(embed=embed)

    bot.run(TOKEN)

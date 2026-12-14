import discord
from discord import app_commands
from discord.ext import commands, tasks
import csv
import io
import aiohttp
import json
import os
import re
from openpyxl import load_workbook
from cogs.ui.character_selector import CharacterSelectorView
import urllib.parse

class ImportTextModal(discord.ui.Modal, title='Import from characterswithoutnumber.app'):
    character_text = discord.ui.TextInput(
        label='Paste "Copy Text" Output Here',
        style=discord.TextStyle.paragraph,
        placeholder='e.g. Rey Chen\nLevel 1 Expert\nSpacer\n\nHP: 1\nAC: 10\n...',
        required=True,
        max_length=4000
    )

    def __init__(self, cog, system):
        super().__init__()
        self.cog = cog
        self.system = system

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=False)
        text = self.character_text.value
        char_data, error = self.cog.parse_cwn_app_text(text, self.system)
        if error:
            await interaction.followup.send(f"❌ Error parsing text: {error}")
            return
            
        safe_name, is_update = self.cog.save_character(interaction.user.id, char_data)
        self.cog._activate_character_for_target(interaction, interaction.user.id, safe_name)
        verb = "Updated" if is_update else "Imported"
        embed = discord.Embed(title=f"✅ Character {verb}: {safe_name}", color=discord.Color.green())
        embed.description = f"Level {char_data['level']} {char_data['class']} ({self.system})"
        embed.add_field(name="HP", value=str(char_data['hp']), inline=True)
        embed.add_field(name="AC", value=str(char_data['ac']), inline=True)
        embed.add_field(name="Attack Bonus", value=f"+{char_data['attack_bonus']}", inline=True)
        embed.set_footer(text=f"Imported {len(char_data['skills'])} skills.")
        await interaction.followup.send(embed=embed, **({"view": actions} if (actions := self.cog._automatic_action_view(interaction, safe_name)) else {}))


class CharactersWithoutNumberView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=300)
        self.add_item(discord.ui.Button(
            label="Create SWN character", style=discord.ButtonStyle.link,
            url="https://characterswithoutnumber.app/swn-character-builder/",
        ))
        self.add_item(discord.ui.Button(
            label="Create CWN character", style=discord.ButtonStyle.link,
            url="https://characterswithoutnumber.app/cwn-character-builder/",
        ))
        self.add_item(discord.ui.Button(
            label="Create WWN character", style=discord.ButtonStyle.link,
            url="https://characterswithoutnumber.app/wwn-character-builder/",
        ))


class CharacterSheetCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.char_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data', 'characters')
        os.makedirs(self.char_dir, exist_ok=True)
        self.awn_sheet_gid = "989086139" # Default GID for AWN Character Sheet tab
        self._voice_webhooks = {}

    async def cog_load(self):
        self.sheet_refresh.start()

    def cog_unload(self):
        self.sheet_refresh.cancel()

    @tasks.loop(minutes=1)
    async def sheet_refresh(self):
        """Keep linked public Sheets current without requiring a command."""
        for character in self.bot.db.list_linked_sheet_characters():
            await self._refresh_linked_character(character["user_id"], character)

    @sheet_refresh.before_loop
    async def before_sheet_refresh(self):
        await self.bot.wait_until_ready()

    def _sheet_import_error(self, error):
        non_character_markers = (
            "does not contain enough labeled character data",
            "doesn't look like a supported character sheet",
            "missing 'name' label in b2",
        )
        if any(marker in str(error).casefold() for marker in non_character_markers):
            return (
                "**This Google Sheets link is not a supported character sheet.** "
                "It appears to be a reference or index workbook, so nothing was imported.\n"
                "Send a character-sheet link, or attach a CSV/TXT/character JSON file."
            )
        return (
            f"**Character import could not finish:** {error}\n"
            "**Try these checks:**\n"
            "1. In Google Sheets, set General access to **Anyone with the link - Viewer**.\n"
            "2. Send the full Google Sheets URL, not a shortened or Drive-folder link.\n"
            "3. Use a supported labeled character sheet, or attach a CSV/TXT/character JSON file.\n"
            "4. If it still fails, send `ticket importsheet failed` and include the link."
        )

    def _characters_without_number_embed(self):
        embed = discord.Embed(
            title="Create a character with Characters Without Number",
            description=(
                "Pick your game below, build and play your character there, then choose **Export JSON**. "
                "Upload that JSON here or run `/importjson` to make it your active DICE character."
            ),
            color=discord.Color.blurple(),
        )
        embed.set_footer(text="Characters Without Number keeps characters in your browser; JSON is the reliable handoff to DICE.")
        return embed

    async def _send_target(self, target, content=None, *, embed=None, view=None, ephemeral=False):
        kwargs = {}
        if embed is not None:
            kwargs["embed"] = embed
        if view is not None:
            kwargs["view"] = view

        if not isinstance(target, discord.Interaction):
            destination = target if hasattr(target, "send") else target.channel
            return await destination.send(content, **kwargs)

        interaction_kwargs = {**kwargs, "ephemeral": ephemeral}
        try:
            if not target.response.is_done():
                return await target.response.send_message(content, **interaction_kwargs)
            return await target.followup.send(content, **interaction_kwargs)
        except discord.NotFound:
            # Interaction webhooks expire. Keep the result in the channel
            # instead of sending an unsolicited DM.
            channel = getattr(target, "channel", None)
            if channel and hasattr(channel, "send"):
                return await channel.send(content, **kwargs)
            raise

    async def _read_attachment_text(self, attachment):
        try:
            raw = await attachment.read()
            return raw.decode("utf-8-sig"), None
        except Exception as e:
            return None, str(e)

    async def _load_sheet_source(self, url=None, attachment=None):
        if attachment:
            text, error = await self._read_attachment_text(attachment)
            if error:
                return None, error, None

            filename = (attachment.filename or "").lower()
            if filename.endswith(".json"):
                data, error = self._parse_json_text(text)
            else:
                data, error = self.parse_awn_google_sheet(text)
            return data, error, None

        if not url:
            return None, "Provide a Google Sheet URL or attach a .csv/.txt/.json file.", None

        data, error = await self.fetch_and_parse_sheet(url)
        return data, error, url

    async def _load_json_source(self, url=None, attachment=None):
        if attachment:
            text, error = await self._read_attachment_text(attachment)
            if error:
                return None, error, None
            return self._parse_json_text(text) + (None,)

        if not url:
            return None, "Provide a JSON URL or attach a .json file.", None

        data, error = await self.fetch_json_character(url)
        return data, error, url

    def _parse_json_text(self, text):
        try:
            data = json.loads(text)
        except Exception as e:
            return None, f"Invalid JSON: {e}"

        return self._normalize_character_data(data)

    def _coerce_int(self, value, default=0):
        if value is None or value == "":
            return default
        if isinstance(value, int):
            return value
        match = re.search(r"-?\d+", str(value))
        return int(match.group(0)) if match else default

    def _normalize_character_data(self, data):
        if not isinstance(data, dict):
            return None, "Character data must be a JSON object."

        from services.charwn_import import convert_charwn
        try:
            from services.dnd_beyond import convert_beyond
            sheet = data.get("data", data)
            if isinstance(sheet, dict) and {"stats", "classes", "inventory", "modifiers", "baseHitPoints"} <= sheet.keys():
                data = convert_beyond(sheet)
            else:
                data = convert_charwn(data)
        except (TypeError, ValueError, KeyError):
            return None, "The character export has invalid stats. Please export it again."

        if 'character_name' in data and 'name' not in data:
            data['name'] = data['character_name']
        if 'Name' in data and 'name' not in data:
            data['name'] = data['Name']

        name = str(data.get('name') or "").strip()
        if not name:
            return None, "I could not find a character name. Add a `name` field or use the AWN character sheet template."

        attributes = data.get('attributes') or data.get('stats') or {}
        if not isinstance(attributes, dict):
            attributes = {}
        stress = data.get('stress') or {}
        if isinstance(stress, str):
            stress = {'general': stress}
        if not isinstance(stress, dict):
            stress = {}

        hp_value = (
            data.get('hp')
            or data.get('hit_points')
            or data.get('hitPoints')
            or data.get('currentHp')
            or data.get('currentHP')
        )
        if isinstance(hp_value, dict):
            hp_value = (
                hp_value.get('current')
                or hp_value.get('value')
                or hp_value.get('max')
            )

        raw_skills = data.get('skills')
        skills = raw_skills if isinstance(raw_skills, dict) else {}
        if isinstance(raw_skills, list):
            skills = {}
            for skill in raw_skills:
                if not isinstance(skill, dict):
                    continue
                skill_name = str(skill.get('name') or skill.get('skill') or "").strip()
                if not skill_name:
                    continue
                skill_value = skill.get('rank')
                if skill_value is None:
                    skill_value = skill.get('level')
                if skill_value is None:
                    skill_value = skill.get('value')
                skills[skill_name] = self._coerce_int(skill_value, 0)

        normalized = {
            **data,
            'name': name,
            'level': self._coerce_int(data.get('level'), 1),
            'class': data.get('class') or data.get('role') or data.get('background') or 'Hero',
            'hp': self._coerce_int(hp_value, 0),
            'ac': self._coerce_int(data.get('ac') or data.get('armor_class'), 10),
            'attack_bonus': self._coerce_int(data.get('attack_bonus') or data.get('attackBonus'), 0),
            'attributes': {
                'strength': self._coerce_int(attributes.get('strength') or attributes.get('str'), 0),
                'dexterity': self._coerce_int(attributes.get('dexterity') or attributes.get('dex'), 0),
                'constitution': self._coerce_int(attributes.get('constitution') or attributes.get('con'), 0),
                'intelligence': self._coerce_int(attributes.get('intelligence') or attributes.get('int'), 0),
                'wisdom': self._coerce_int(attributes.get('wisdom') or attributes.get('wis'), 0),
                'charisma': self._coerce_int(attributes.get('charisma') or attributes.get('cha'), 0),
            },
            'skills': skills,
            'weapons': data.get('weapons') if isinstance(data.get('weapons'), list) else [],
            'strain': data.get('strain') or data.get('system_strain') or data.get('systemStrain'),
            'stress': stress,
            'system': data.get('system') or 'SWN',
        }
        return normalized, None
        
    async def get_active_character_data(self, ctx_or_int, allow_none=False):
        """Smart helper to get character data for a channel. 
        If allow_none=True, will return None instead of erroring for guest users."""
        is_int = isinstance(ctx_or_int, discord.Interaction)
        user_id = ctx_or_int.user.id if is_int else ctx_or_int.author.id
        channel = ctx_or_int.channel
        channel_id = str(channel.id)
        category_id = str(channel.category_id) if hasattr(channel, 'category_id') and channel.category_id else None
        
        char_data = self.bot.db.get_active_character(user_id, channel_id, category_id)
        char_names = self.bot.db.get_user_characters(user_id)
        if not char_names:
            if allow_none: return None
            
            msg = "❌ You have no characters! Use `/importtext` or drag-and-drop a JSON to load one."
            await self._send_target(ctx_or_int, msg, ephemeral=is_int)
            return None

        if char_data:
            return await self._refresh_linked_character(user_id, char_data)

        if len(char_names) == 1:
            char_name = char_names[0]
            target_id = category_id or channel_id
            self.bot.db.bind_character(user_id, target_id, 'category' if category_id else 'channel', char_name)
            return await self._refresh_linked_character(
                user_id, self.bot.db.get_character(user_id, char_name)
            )

        view = CharacterSelectorView(user_id, char_names, has_category=bool(category_id))
        prompt = f"🎭 Which character are you playing in **{channel.category.name if category_id else channel.name}**?"
        if is_int:
            await self._send_target(ctx_or_int, prompt, view=view, ephemeral=True)
        else:
            await ctx_or_int.send(prompt, view=view)

        await view.wait()
        if view.selected_value:
            target_id = category_id if view.selected_scope == 'category' else channel_id
            self.bot.db.bind_character(user_id, target_id, view.selected_scope, view.selected_value)
            return self.bot.db.get_character(user_id, view.selected_value)
        return None

    async def _refresh_linked_character(self, user_id, char_data):
        """Read a linked sheet before use so it remains the source of truth."""
        source_url = char_data.get("source_url")
        if not source_url or "docs.google.com/spreadsheets" not in source_url:
            return char_data
        updated, error = await self.fetch_and_parse_sheet(source_url)
        if error:
            return char_data

        # Portraits and free-form additions live in DICE; do not erase them
        # when the spreadsheet is refreshed.
        for key in ("portrait_url", "notes", "equipment"):
            if char_data.get(key):
                updated[key] = char_data[key]
        character_name = char_data["name"]
        source_name = str(updated.get("name") or "").strip()
        if source_name and source_name != character_name:
            self.bot.db.rename_character(user_id, character_name, source_name)
            character_name = source_name
        self.bot.db.save_character(
            user_id, character_name, updated.get("system", "SWN"), updated, source_url
        )
        return self.bot.db.get_character(user_id, character_name)

    def save_character(self, user_id, char_data, name_override=None, source_url=None):
        char_data, error = self._normalize_character_data(char_data)
        if error:
            raise ValueError(error)
        char_name = name_override or char_data.get('name', 'Unknown')
        safe_name = "".join([c for c in char_name if c.isalpha() or c.isdigit() or c==' ']).strip()
        if not safe_name:
            safe_name = "Imported Character"
        is_update = self.bot.db.get_character(user_id, safe_name) is not None
        self.bot.db.save_character(user_id, safe_name, char_data.get('system', 'SWN'), char_data, source_url)
        return safe_name, is_update

    def _activate_character_for_target(self, target, user_id, character_name, prefer_current_channel=False):
        """Make a character immediately usable in the requested conversation scope."""
        channel = target.channel
        category_id = getattr(channel, "category_id", None)
        target_id = channel.id if prefer_current_channel else (category_id or channel.id)
        target_type = "channel" if prefer_current_channel or not category_id else "category"
        self.bot.db.bind_character(user_id, target_id, target_type, character_name)
        self.bot.db.register_server_character(
            getattr(getattr(target, "guild", None), "id", None), user_id, character_name
        )
        return target_type

    async def handle_quick_character_switch(self, message):
        """Switch on an exact `!Character Name` match without guessing chat intent."""
        content = str(getattr(message, "content", "") or "").strip()
        if not content.startswith("!") or len(content) < 2:
            return False

        requested = content[1:].strip()
        if not requested:
            return False

        # Registered commands always win, even if a character shares a name
        # with one of them.
        command_word = requested.split(maxsplit=1)[0].lower()
        if self.bot.get_command(command_word):
            return False

        user_id = message.author.id
        names = self.bot.db.get_user_characters(user_id)
        character_name = next(
            (name for name in names if name.casefold() == requested.casefold()),
            None,
        )
        if not character_name:
            return False

        target_type = self._activate_character_for_target(
            message, user_id, character_name, prefer_current_channel=True
        )
        await self._send_target(message,
            f"🎭 Switched to **{character_name}** for this {target_type}.",
            view=self._automatic_action_view(message, character_name)
        )
        return True

    def _automatic_action_view(self, target, name):
        # Action buttons follow a loaded character in every server.
        if getattr(target, "guild", None) is None:
            return None
        user =target.user if isinstance(target, discord.Interaction) else target.author
        if not self.bot.db.get_character(user.id, name):
            return None
        from cogs.ui.action_panel import PanelView
        return PanelView(self, user.id, self.bot.db.get_user_characters(user.id), name)

    async def _save_imported_character(self, target, char_data, source_url=None, source_name="sheet", name_override=None, show_panel=True):
        is_int = isinstance(target, discord.Interaction)
        user_id = target.user.id if is_int else target.author.id
        try:
            safe_name, is_update = self.save_character(
                user_id, char_data, name_override=name_override, source_url=source_url
            )
        except ValueError as e:
            msg = f"Error: {e}"
            await self._send_target(target, msg)
            return

        verb = "Updated" if is_update else "Imported"
        target_type = self._activate_character_for_target(target, user_id, safe_name)
        msg = (
            f"{verb} **{safe_name}** from {source_name} and made them active for this {target_type}.\n"
            "Your character is ready."
        )
        if show_panel:
            await self._send_target(target, msg, view=self._automatic_action_view(target, safe_name))
        else:
            from services.public_panels import OpenCharacterPanel
            await self._send_target(target, f"Saved **{safe_name}** ({char_data['system']}). Click below, or use /panel anytime.",
                                    view=OpenCharacterPanel(self.bot, user_id, safe_name))

    @app_commands.command(name="sheet")
    async def sheet_slash(self, interaction: discord.Interaction, view: str = "combat"):
        char_data = await self.get_active_character_data(interaction)
        if char_data: await self._send_sheet_embed(interaction, char_data, view)

    @commands.group(name="sheet", aliases=["s", "sc", "sf"], invoke_without_command=True)
    async def sheet_prefix(self, ctx, view: str = "combat"):
        if ctx.invoked_with == "sc": view = "combat"
        elif ctx.invoked_with == "sf": view = "full"
        char_data = await self.get_active_character_data(ctx)
        if char_data: await self._send_sheet_embed(ctx, char_data, view)

    @sheet_prefix.command(name="full", help="Show your active character's full sheet.")
    async def sheet_full(self, ctx):
        char_data = await self.get_active_character_data(ctx)
        if char_data:
            await self._send_sheet_embed(ctx, char_data, "full")

    @staticmethod
    def _apply_sheet_addition(char_data, kind: str, details: str):
        """Apply a small, explicit conversational character-sheet change."""
        kind = (kind or "").casefold().strip()
        details = (details or "").strip()
        if kind in {"gear", "equipment", "item"}:
            if not details:
                return None, "Tell me what gear to add, e.g. `!sheet add gear ancient cyberdeck`."
            equipment = char_data.setdefault("equipment", [])
            if not isinstance(equipment, list):
                equipment = char_data["equipment"] = [str(equipment)]
            equipment.append(details)
            return "gear", f"Added **{details}** to {char_data['name']}'s gear."

        if kind in {"skill", "skills"}:
            match = re.fullmatch(r"(.+?)\s+([+-]?[0-5])", details)
            if not match:
                return None, "Use `!sheet add skill <name> <level>`, e.g. `!sheet add skill Notice 1`."
            requested_name, level = match.group(1).strip(), int(match.group(2))
            skills = char_data.setdefault("skills", {})
            existing_name = next((name for name in skills if name.casefold() == requested_name.casefold()), requested_name.title())
            skills[existing_name] = level
            return "skill", f"Set **{existing_name}** to **{level:+d}** for {char_data['name']}."

        if kind in {"note", "notes"}:
            note = details
        else:
            # A plain sentence becomes a character note, allowing natural
            # updates such as `!sheet add survived the reactor accident`.
            note = " ".join(part for part in (kind, details) if part)
        if not note:
            return None, "Try `!sheet add note <what changed>`, `gear <item>`, `skill <name> <level>`, or attach an image with `!sheet add image`."
        notes = char_data.setdefault("notes", [])
        if not isinstance(notes, list):
            notes = char_data["notes"] = [str(notes)]
        notes.append(note)
        return "note", f"Added a note to {char_data['name']}: {note}"

    @sheet_prefix.command(name="add", help="Add an image, gear, skill, or note to your active character.")
    async def sheet_add(self, ctx, kind: str = "note", *, details: str = ""):
        if kind.casefold() in {"image", "portrait", "picture"}:
            target_char = await self._select_portrait_character(ctx, details or None)
            if target_char:
                await self._set_portrait(ctx, target_char, None)
            return
        char_data = await self.get_active_character_data(ctx)
        if not char_data:
            return
        change_kind, message = self._apply_sheet_addition(char_data, kind, details)
        if not change_kind:
            await ctx.send(f"❌ {message}")
            return
        self.bot.db.save_character(
            ctx.author.id, char_data["name"], char_data.get("system", "SWN"), char_data,
            char_data.get("source_url"),
        )
        await ctx.send(f"✅ {message}")

    async def _send_sheet_embed(self, target, char_data, view):
        is_int = isinstance(target, discord.Interaction)
        system_display = char_data.get('system', 'SWN').upper()
        color = discord.Color.blue()
        if system_display == "WWN": color = discord.Color.dark_red()
        elif system_display == "CWN": color = discord.Color.dark_grey()
            
        embed = discord.Embed(title=f"Character Sheet: {char_data['name']}", color=color)
        embed.set_author(name=f"Level {char_data['level']} {char_data.get('class', 'Hero')} ({system_display})")
        if char_data.get('portrait_url'): embed.set_thumbnail(url=char_data['portrait_url'])
        
        combat_parts = [
            f"**HP:** {char_data['hp']}",
            f"**AC:** {char_data['ac']}",
            f"**Attack Bonus:** +{char_data['attack_bonus']}",
        ]
        if char_data.get('strain'):
            combat_parts.append(f"**Strain:** {char_data['strain']}")
        stress = char_data.get('stress') or {}
        if stress:
            stress_text = ", ".join([f"{str(k).title()} {v}" for k, v in stress.items() if v not in (None, "")])
            if stress_text:
                combat_parts.append(f"**Stress:** {stress_text}")
        embed.add_field(name="Combat", value="  |  ".join(combat_parts), inline=False)
        embed.add_field(name="Attributes", value=", ".join([f"**{k.upper()}**: {v:+d}" for k, v in char_data['attributes'].items()]), inline=False)
        
        trained = {k: v for k, v in char_data.get('skills', {}).items() if v >= 0}
        if trained: embed.add_field(name="Skills", value=", ".join([f"{k.capitalize()} {v:+d}" for k, v in trained.items()]), inline=False)
        
        if char_data.get('weapons'):
            embed.add_field(name="Weapons", value="\n".join([f"• **{w['name']}**: To Hit {w['to_hit']:+d}, Dmg {w['damage']}" for w in char_data['weapons']]), inline=False)
            
        if char_data.get('weapons'):
            weapon_details = []
            for weapon in char_data['weapons']:
                detail_parts = []
                if weapon.get('range'):
                    detail_parts.append(f"Range {weapon['range']}")
                if weapon.get('shock'):
                    detail_parts.append(f"Shock {weapon['shock']}")
                if weapon.get('trauma_die'):
                    detail_parts.append(f"Trauma Die {weapon['trauma_die']}")
                if weapon.get('trauma_rating'):
                    detail_parts.append(f"Trauma Rating {weapon['trauma_rating']}")
                if weapon.get('trauma'):
                    detail_parts.append(f"Trauma {weapon['trauma']}")
                if detail_parts:
                    weapon_details.append(f"**{weapon.get('name', 'Weapon')}**: " + ", ".join(detail_parts))
            if weapon_details:
                embed.add_field(name="Weapon Details", value="\n".join(weapon_details)[:1024], inline=False)

        if view == "full":
            if char_data.get('foci'): embed.add_field(name="Foci", value=", ".join(char_data['foci']), inline=False)
            if char_data.get('equipment'):
                eq_text = ", ".join(char_data['equipment'])
                embed.add_field(name="Equipment", value=eq_text[:1020] + "..." if len(eq_text)>1024 else eq_text, inline=False)
            if char_data.get("notes"):
                notes = char_data["notes"] if isinstance(char_data["notes"], list) else [char_data["notes"]]
                embed.add_field(name="Notes", value="\n".join(f"• {note}" for note in notes)[-1024:], inline=False)

        await self._send_target(target, embed=embed, view=self._automatic_action_view(target, char_data["name"]))

    @app_commands.command(name="portrait")
    async def portrait_slash(self, interaction: discord.Interaction, url: str = None, name: str = None):
        user_id = interaction.user.id
        char_names = self.bot.db.get_user_characters(user_id)
        if not char_names:
            await interaction.response.send_message("❌ Import a character first!", ephemeral=True)
            return
        target_char = name or (char_names[0] if len(char_names)==1 else None)
        if not target_char:
            view = CharacterSelectorView(user_id, char_names)
            await interaction.response.send_message("🖼️ Which character?", view=view, ephemeral=True)
            await view.wait()
            target_char = view.selected_value
        if target_char: await self._set_portrait(interaction, target_char, url)

    @commands.command(name="portrait")
    async def portrait_prefix(self, ctx, *, name_or_url: str = None):
        attached_image = bool(ctx.message.attachments)
        target_char = await self._select_portrait_character(
            ctx, name_or_url if attached_image else None
        )
        if target_char:
            await self._set_portrait(ctx, target_char, None if attached_image else name_or_url)

    async def _select_portrait_character(self, target, requested_name=None):
        """Require an explicit name whenever portraits could affect multiple sheets."""
        is_int = isinstance(target, discord.Interaction)
        user_id = target.user.id if is_int else target.author.id
        char_names = self.bot.db.get_user_characters(user_id)
        if requested_name:
            selected = next(
                (name for name in char_names if name.casefold() == requested_name.casefold()),
                None,
            )
            if selected:
                return selected
            await self._send_target(
                target,
                f"❌ I could not find **{requested_name}**. Your characters: {', '.join(char_names) or 'none'}.",
                ephemeral=is_int,
            )
            return None
        if len(char_names) == 1:
            return char_names[0]
        if len(char_names) > 1:
            await self._send_target(
                target,
                "🖼️ To avoid changing the wrong character, name the portrait target: "
                "`!portrait <character name>` with the image attached, or "
                "`!sheet add image <character name>` with the image attached.",
                ephemeral=is_int,
            )
            return None
        await self._send_target(target, "❌ Import a character first!", ephemeral=is_int)
        return None

    async def _set_portrait(self, target, char_name, url):
        is_int = isinstance(target, discord.Interaction)
        image_url = url or (target.message.attachments[0].url if not is_int and target.message.attachments else None)
        if not image_url:
            msg = "❌ Provide a URL or attach an image."
            await self._send_target(target, msg, ephemeral=is_int)
            return
        char_data = self.bot.db.get_character(target.user.id if is_int else target.author.id, char_name)
        if not char_data:
            await self._send_target(target, "❌ That character is not yours.", ephemeral=is_int)
            return
        char_data['portrait_url'] = image_url
        self.bot.db.save_character(target.user.id if is_int else target.author.id, char_name, char_data.get('system', 'SWN'), char_data)
        embed = discord.Embed(title=f"✅ Portrait Set for {char_name}", color=discord.Color.green())
        embed.set_thumbnail(url=image_url)
        await self._send_target(target, embed=embed)

    async def _portrait_bytes(self, portrait_url):
        if not portrait_url:
            return None
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(portrait_url) as response:
                    if response.status != 200 or not response.content_type.startswith("image/"):
                        return None
                    image = await response.read()
                    return image if len(image) <= 8 * 1024 * 1024 else None
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None

    async def _character_voice_webhook(self, channel, user_id, character):
        """Use a per-character webhook whose avatar Discord stores directly."""
        character_name = character["name"]
        webhook_name = f"DICE Voice {str(user_id)[-6:]} {character_name}"[:80]
        cache_key = (getattr(getattr(channel, "guild", None), "id", None), channel.id, str(user_id), character_name.casefold())
        portrait_url = character.get("portrait_url") or ""
        cached = self._voice_webhooks.get(cache_key)
        if cached and cached[1] == portrait_url:
            return cached[0]
        portrait = await self._portrait_bytes(portrait_url)
        try:
            webhook = next(
                (hook for hook in await channel.webhooks()
                 if hook.name == webhook_name and getattr(hook.user, "id", None) == self.bot.user.id),
                None,
            )
            if webhook:
                if portrait:
                    webhook = await webhook.edit(avatar=portrait, reason="Refresh DICE character portrait")
            else:
                webhook = await channel.create_webhook(
                    name=webhook_name, avatar=portrait, reason="DICE in-character posting"
                )
            self._voice_webhooks[cache_key] = (webhook, portrait_url)
            return webhook
        except (discord.Forbidden, discord.HTTPException):
            return None

    @commands.command(name="ic", aliases=["incharacter"])
    async def in_character_prefix(self, ctx, *, message: str = ""):
        """Post as the selected character, using their portrait as the avatar."""
        if not ctx.guild or not message.strip():
            await ctx.send("Use `!ic <what your character says or does>`.")
            return
        if len(message) > 2000:
            await ctx.send("❌ In-character messages must be 2,000 characters or fewer.")
            return
        character = await self.get_active_character_data(ctx)
        if not character:
            return
        portrait = character.get("portrait_url") or str(ctx.author.display_avatar.url)
        # A player with one character can set the portrait in the same first
        # in-character post, without a separate setup command.
        if ctx.message.attachments and len(self.bot.db.get_user_characters(ctx.author.id)) == 1:
            portrait = ctx.message.attachments[0].url
            character["portrait_url"] = portrait
            self.bot.db.save_character(
                ctx.author.id, character["name"], character.get("system", "SWN"), character,
                character.get("source_url"),
            )
        webhook = await self._character_voice_webhook(ctx.channel, ctx.author.id, character)
        if not webhook:
            await ctx.send("❌ I need **Manage Webhooks** in this channel to post as your character.")
            return
        try:
            await webhook.send(
                message,
                username=character["name"],
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.HTTPException):
            await ctx.send("❌ I could not post as your character in this channel.")
            return
        try:
            await ctx.message.delete()
        except (discord.Forbidden, discord.HTTPException):
            pass

    @app_commands.command(name="bind")
    async def bind_slash(self, interaction: discord.Interaction, name: str = None, scope: str = "category"):
        await self._perform_bind(interaction, name, scope)

    @commands.command(name="bind")
    async def bind_prefix(self, ctx, name: str = None, scope: str = "category"):
        await self._perform_bind(ctx, name, scope)

    async def _perform_bind(self, target, name, scope):
        is_int = isinstance(target, discord.Interaction)
        user = target.user if is_int else target.author
        char_names = self.bot.db.get_user_characters(user.id)
        if not char_names:
            msg = "❌ No characters found."
            await self._send_target(target, msg, ephemeral=is_int)
            return
        target_char = name
        if not target_char:
            view = CharacterSelectorView(user.id, char_names, has_category=True)
            prompt = "🎭 Bind which character?"
            await self._send_target(target, prompt, view=view, ephemeral=is_int)
            await view.wait()
            if not view.selected_value: return
            target_char, scope = view.selected_value, view.selected_scope
        
        target_id = target.channel.id if not scope=="category" else (target.channel.category_id or target.channel.id)
        real_scope = scope if (scope=="category" and target.channel.category_id) else "channel"
        self.bot.db.bind_character(user.id, target_id, real_scope, target_char)
        if is_int:
            await self._send_target(target, f"Bound **{target_char}** to {real_scope}.", ephemeral=True, view=self._automatic_action_view(target, target_char))
            return
        await self._send_target(target, f"✅ Bound **{target_char}** to {real_scope}.", view=self._automatic_action_view(target, target_char))

    @app_commands.command(name="importtext")
    async def importtext(self, interaction: discord.Interaction, system: str = "SWN"):
        await interaction.response.send_modal(ImportTextModal(self, system))

    @app_commands.command(name="characterswithoutnumber", description="Create a character and import it into DICE.")
    async def characters_without_number_slash(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            embed=self._characters_without_number_embed(), view=CharactersWithoutNumberView(), ephemeral=True
        )

    @commands.command(name="characterswithoutnumber", aliases=["charbuilder", "makecharacter"])
    async def characters_without_number_prefix(self, ctx):
        await ctx.send(embed=self._characters_without_number_embed(), view=CharactersWithoutNumberView())

    async def _import_sheet_slash(self, interaction: discord.Interaction, url: str = None, file: discord.Attachment = None, name: str = None):
        await interaction.response.defer()
        char_data, error, source_url = await self._load_sheet_source(url, file)
        if error:
            await interaction.followup.send(self._sheet_import_error(error))
            return

        await self._save_imported_character(
            interaction, char_data, source_url=source_url, source_name="Google Sheets", name_override=name
        )

    @app_commands.command(name="importsheet", description="Import a character from a Google Sheet (AWN Template)")
    @app_commands.describe(url="The Google Sheet URL", file="Optional uploaded CSV/JSON file")
    @app_commands.describe(name="Optional name to keep multiple sheets with the same in-sheet name")
    async def importsheet_slash(self, interaction: discord.Interaction, url: str = None, file: discord.Attachment = None, name: str = None):
        await self._import_sheet_slash(interaction, url, file, name)

    @app_commands.command(name="import", description="Import a character from a Google Sheet or uploaded sheet file.")
    @app_commands.describe(url="The Google Sheet URL", file="Optional uploaded CSV, TXT, or JSON file")
    @app_commands.describe(name="Optional name to keep multiple sheets with the same in-sheet name")
    async def import_slash(self, interaction: discord.Interaction, url: str = None, file: discord.Attachment = None, name: str = None):
        await self._import_sheet_slash(interaction, url, file, name)

    @commands.command(name="importsheet", aliases=["import", "uploadsheet", "sheetupload"])
    async def importsheet_prefix(self, ctx, url: str = None, *, name: str = None):
        attachment = ctx.message.attachments[0] if ctx.message.attachments else None
        char_data, error, source_url = await self._load_sheet_source(url, attachment)
        if error:
            await ctx.send(self._sheet_import_error(error))
            return

        await self._save_imported_character(
            ctx, char_data, source_url=source_url, source_name="Google Sheets", name_override=name
        )

    async def _perform_sync(self, target, character=None, url=None):
        is_int = isinstance(target, discord.Interaction)
        user = target.user if is_int else target.author

        if character:
            char_data = self.bot.db.get_character(user.id, character)
            if not char_data:
                names = self.bot.db.get_user_characters(user.id)
                available = ", ".join(f"**{name}**" for name in names) or "none"
                await self._send_target(target, f"I could not find **{character}**. Your saved characters are: {available}.", ephemeral=is_int)
                return
        else:
            char_data = await self.get_active_character_data(target)

        if not char_data:
            return

        source_url = url or char_data.get("source_url")
        if not source_url:
            await self._send_target(
                target,
                f"**{char_data['name']}** was imported from a file, so it has no live Google Sheet link. "
                f"Run `/sync character:{char_data['name']} url:<Google Sheet link>` once to link and refresh it. "
                "After that, `/sync` and `/update` can reuse the saved link.",
                ephemeral=is_int,
            )
            return

        new_data, error = await self.fetch_and_parse_sheet(source_url)
        if error:
            await self._send_target(target, f"❌ Sync failed for **{char_data['name']}**: {error}", ephemeral=is_int)
            return

        # Refresh the selected record even when the sheet's displayed name was
        # changed or parsed differently. This prevents accidental duplicates.
        self.save_character(
            user.id,
            new_data,
            name_override=char_data["name"],
            source_url=source_url,
        )
        await self._send_target(target, f"🔄 Synced **{char_data['name']}** and saved its live Sheet link.", ephemeral=is_int)

    @app_commands.command(name="sync", description="Refresh a saved character from its Google Sheet.")
    @app_commands.describe(
        character="Optional saved character name; otherwise uses the bound character",
        url="Optional Google Sheet URL to link this character for future syncs",
    )
    async def sync_slash(self, interaction: discord.Interaction, character: str = None, url: str = None):
        await interaction.response.defer(ephemeral=True)
        await self._perform_sync(interaction, character, url)

    @app_commands.command(name="update", description="Refresh a saved character from its Google Sheet.")
    @app_commands.describe(
        character="Optional saved character name; otherwise uses the bound character",
        url="Optional Google Sheet URL to link this character for future updates",
    )
    async def update_slash(self, interaction: discord.Interaction, character: str = None, url: str = None):
        await interaction.response.defer(ephemeral=True)
        await self._perform_sync(interaction, character, url)

    @commands.command(name="update", aliases=["up"])
    async def update_prefix(self, ctx, *, character: str = None):
        await self._perform_sync(ctx, character)

    @commands.command(name="sync")
    async def sync_prefix(self, ctx, *, character: str = None):
        await self._perform_sync(ctx, character)

    @app_commands.command(name="importjson", description="Import a character from a raw JSON URL or uploaded file.")
    @app_commands.describe(url="The JSON URL", file="Optional uploaded JSON file")
    async def importjson_slash(self, interaction: discord.Interaction, url: str = None, file: discord.Attachment = None):
        await interaction.response.defer()
        char_data, error, source_url = await self._load_json_source(url, file)
        if error:
            await interaction.followup.send(f"Error: {error}\nAttach a character JSON file or provide a direct JSON URL with a character name.")
            return

        await self._save_imported_character(interaction, char_data, source_url=source_url, source_name="JSON")

    @commands.command(name="importjson", aliases=["uploadjson"])
    async def importjson_prefix(self, ctx, url: str = None):
        attachment = ctx.message.attachments[0] if ctx.message.attachments else None
        char_data, error, source_url = await self._load_json_source(url, attachment)
        if error:
            await ctx.send(f"Error: {error}\nAttach a character JSON file or provide a direct JSON URL with a character name.")
            return

        await self._save_imported_character(ctx, char_data, source_url=source_url, source_name="JSON")

    async def fetch_json_character(self, url):
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url) as resp:
                    if resp.status != 200:
                        return None, f"Failed to download JSON (Status {resp.status})."
                    data = await resp.json()
                    return self._normalize_character_data(data)
        except Exception as e:
            return None, str(e)

    async def fetch_and_parse_sheet(self, url):
        from services.dnd_beyond import beyond_url
        endpoint = beyond_url(url)
        if endpoint:
            return await self.fetch_json_character(endpoint)
        # Extract Sheet ID and GID
        if url.endswith('.json') or 'json' in url.lower():
            return await self.fetch_json_character(url)

        match = re.search(r'/spreadsheets/d/([a-zA-Z0-9-_]+)', url)
        if not match: return None, "Invalid Google Sheet URL."
        sheet_id = match.group(1)
        
        gid = None
        gid_match = re.search(r'gid=([0-9]+)', url)
        if gid_match: gid = gid_match.group(1)
        
        # AWN template specific: If user provides the Welcome tab GID, switch to Character Sheet GID
        if gid == "1671565117": gid = self.awn_sheet_gid

        candidate_gids = []
        if gid:
            candidate_gids.append(gid)
        else:
            candidate_gids.append("0")
        for fallback_gid in (self.awn_sheet_gid, "0"):
            if fallback_gid not in candidate_gids:
                candidate_gids.append(fallback_gid)
        
        errors = []
        try:
            async with aiohttp.ClientSession() as session:
                # Google CSV exports omit values stored in merged cells in this
                # SWN:R template, including the character name. XLSX retains
                # the full cell grid and evaluated formula values.
                xlsx_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=xlsx"
                async with session.get(xlsx_url) as response:
                    if response.status == 200:
                        xlsx_data = await response.read()
                        data, error = self.parse_google_sheet_xlsx(xlsx_data, "Character Sheet")
                        if not error:
                            return data, None
                        errors.append(f"xlsx: {error}")
                    else:
                        errors.append(f"xlsx: download status {response.status}")
                for candidate_gid in candidate_gids:
                    # Some publicly shared Sheets reject the export endpoint
                    # but accept the documented visualization CSV endpoint.
                    csv_urls = (
                        f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?tqx=out:csv&gid={candidate_gid}",
                        f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={candidate_gid}",
                    )
                    for csv_url in csv_urls:
                        async with session.get(csv_url) as resp:
                            if resp.status != 200:
                                errors.append(f"gid {candidate_gid}: download status {resp.status}")
                                continue
                            content = await resp.text()
                        data, error = self.parse_awn_google_sheet(content)
                        if not error:
                            return data, None
                        errors.append(f"gid {candidate_gid}: {error}")

                if errors:
                    return None, "Could not parse any visible sheet tab. " + " | ".join(errors[:3])
                return None, "Could not find a visible sheet tab to import."
        except Exception as e:
            return None, str(e)

    def parse_google_sheet_xlsx(self, raw_data, preferred_sheet=None):
        """Parse an exported Google workbook while preserving merged cells."""
        try:
            workbook = load_workbook(io.BytesIO(raw_data), data_only=True, read_only=True)
            if preferred_sheet in workbook.sheetnames:
                worksheet = workbook[preferred_sheet]
            elif "Character" in workbook.sheetnames:
                worksheet = workbook["Character"]
            else:
                worksheet = workbook.active
            rows = [
                ["" if value is None else str(value).strip() for value in row]
                for row in worksheet.iter_rows(values_only=True)
            ]
            if rows and rows[0] and "cities without number" in str(rows[0][0]).casefold():
                return self.parse_cwn_native_google_sheet(rows)
            data, error = self.parse_swn_alternate_google_sheet(rows)
            if not error:
                return data, None
            data, error = self.parse_swnr_google_sheet(rows)
            if not error:
                return data, None
            data, error = self.parse_score_mod_google_sheet(rows)
            if not error:
                return data, None
            return self.parse_labeled_google_sheet(rows)
        except Exception as exc:
            return None, f"XLSX parsing error: {exc}"

    def parse_score_mod_google_sheet(self, rows):
        """Community WWN/SWN sheet: an Attribute | Score | Mod table and a
        free-text skills cell such as "stab-2, exert-0, Notice-0"."""
        def cell(row, column, default=""):
            try:
                return str(rows[row][column]).strip()
            except (IndexError, TypeError):
                return default

        def numeric(value):
            return bool(re.fullmatch(r"[+-]?\d+(?:\.0+)?", value))

        def find(label, max_row=None):
            label = label.casefold()
            for r, row in enumerate(rows[:max_row] if max_row else rows):
                for c, value in enumerate(row):
                    if str(value).strip().casefold() == label:
                        return r, c
            return None

        def number_below(label, default=0, spread=0, max_row=None):
            found = find(label, max_row)
            if not found:
                return default
            r, c = found
            for rr in range(r + 1, min(r + 4, len(rows))):
                for cc in range(max(0, c - spread), c + spread + 1):
                    if numeric(cell(rr, cc)):
                        return self._coerce_int(cell(rr, cc))
            return default

        header = None
        for r, row in enumerate(rows[:15]):
            lowered = [str(v).strip().casefold() for v in row]
            if {"attribute", "score", "mod"} <= set(lowered):
                header = r, lowered.index("attribute"), lowered.index("mod")
                break
        if not header:
            return None, "Not the score/mod character-sheet layout."
        r0, name_col, mod_col = header
        names = {"strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma"}
        attributes = {}
        for r in range(r0 + 1, min(r0 + 8, len(rows))):
            if cell(r, name_col).casefold() in names:
                attributes[cell(r, name_col).casefold()] = self._coerce_int(cell(r, mod_col))
        if len(attributes) < 6:
            return None, "Attribute table incomplete."

        found = find("name", 6)
        name = ""
        if found:
            name = next((cell(found[0], c) for c in range(found[1] + 1, found[1] + 12) if cell(found[0], c)), "")
        if not name:
            return None, "No character name."
        found = find("class", 6)
        char_class = next((cell(found[0], c) for c in range(found[1] + 1, found[1] + 12) if cell(found[0], c)), "") if found else ""

        skills = {}
        found = find("skills")
        if found:
            r, c = found
            text = ""
            for rr in range(r + 1, min(r + 4, len(rows))):
                text = next((cell(rr, cc) for cc in range(c, c + 12) if cell(rr, cc)), "")
                if text:
                    break
            for skill, level in re.findall(r"([A-Za-z][A-Za-z ]*?)\s*[-:=]\s*([+-]?\d+)", text):
                skills[skill.strip().casefold()] = int(level)

        attack_bonus = number_below("class attack bonus")
        best_mod = max(attributes["strength"], attributes["dexterity"])
        weapons = []
        for r, row in enumerate(rows):
            lowered = [str(v).strip().casefold() for v in row]
            if "weapon" in lowered and "damage" in lowered:
                w_col, d_col = lowered.index("weapon"), lowered.index("damage")
                b_col = lowered.index("bonus") if "bonus" in lowered else None
                for rr in range(r + 1, min(r + 8, len(rows))):
                    weapon, damage = cell(rr, w_col), cell(rr, d_col)
                    if not weapon or not damage:
                        continue
                    bonus = cell(rr, b_col) if b_col is not None else ""
                    to_hit = self._coerce_int(bonus) if numeric(bonus) else attack_bonus + best_mod
                    if re.fullmatch(r"\d+d\d+", damage) and best_mod:
                        damage = f"{damage}{best_mod:+d}"
                    weapons.append({"name": weapon, "to_hit": to_hit, "damage": damage})
                break

        saves = {}
        for save in ("physical", "evasion", "mental", "luck"):
            found = find(save)
            if found:
                value = next((cell(found[0], c) for c in range(found[1] + 1, found[1] + 8) if numeric(cell(found[0], c))), "")
                if value:
                    saves[save] = self._coerce_int(value)

        is_wwn = any("mage arts" in str(v).casefold() or "tradition" in str(v).casefold() for row in rows for v in row)
        return self._normalize_character_data({
            "name": name,
            "level": number_below("level", 1, spread=3, max_row=4),
            "class": char_class or "Hero",
            "hp": number_below("hit points", 0),
            "ac": number_below("armor class", 10),
            "attack_bonus": attack_bonus,
            "attributes": attributes,
            "skills": skills,
            "weapons": weapons,
            "saves": saves,
            "system": "WWN" if is_wwn else "SWN",
        })

    def parse_swnr_google_sheet(self, rows):
        """Read the current SWN:R template's stable, merged-cell layout."""
        def cell(row, column, default=""):
            try:
                return str(rows[row][column]).strip()
            except (IndexError, TypeError):
                return default

        if cell(1, 1).casefold() != "name" or cell(5, 7).casefold() != "skills":
            return None, "Not the SWN:R character-sheet layout."

        def number(row, column, default=0):
            return self._coerce_int(cell(row, column), default)

        attributes = {
            "strength": number(19, 5), "dexterity": number(20, 5),
            "constitution": number(21, 5), "intelligence": number(22, 5),
            "wisdom": number(23, 5), "charisma": number(24, 5),
        }
        skills = {}
        for row in range(6, min(41, len(rows))):
            skill_name = cell(row, 7)
            if skill_name.casefold() in {"foci", "focus", "psychic skills"}:
                break
            level = cell(row, 9)
            if skill_name and re.fullmatch(r"[+-]?\d+(?:\.0+)?", level):
                skill_level = self._coerce_int(level)
                skills[skill_name.casefold()] = skill_level

        weapons = []
        if cell(10, 19).casefold() == "weapons" and cell(10, 20).casefold() == "tohit":
            for row in range(11, min(23, len(rows))):
                name, hit, damage = cell(row, 19), cell(row, 20), cell(row, 21)
                if name and re.fullmatch(r"[+-]?\d+(?:\.0+)?", hit) and damage:
                    # A star after the die is the sheet's burst-capability marker.
                    damage = re.sub(r"(\d+[dD]\d+)\*(?=[+-]|$)", r"\1", damage)
                    weapons.append({"name": name, "to_hit": self._coerce_int(hit), "damage": damage})
        saves = {}
        for row in range(26, 29):
            name = cell(row, 1).casefold()
            if name in {"physical", "evasion", "mental"} and cell(row, 4):
                saves[name] = number(row, 4)

        return self._normalize_character_data({
            "name": cell(1, 2),
            "level": number(1, 8, 1),
            "class": cell(2, 2) or "Hero",
            "hp": number(13, 2),
            "ac": number(13, 5, 10),
            "attack_bonus": number(11, 5),
            "attributes": attributes,
            "skills": skills,
            "weapons": weapons,
            "saves": saves,
            "system": "SWN",
        })

    def parse_swn_alternate_google_sheet(self, rows):
        """Read the older SWN layout with combat stats at AD:AG."""
        def cell(row, column, default=""):
            try:
                return str(rows[row][column]).strip()
            except (IndexError, TypeError):
                return default

        if cell(1, 1).casefold() != "name" or cell(2, 29).casefold() != "current hp":
            return None, "Not the alternate SWN character-sheet layout."

        attributes = {
            name: self._coerce_int(cell(row, 10))
            for name, row in (
                ("strength", 8), ("dexterity", 9), ("constitution", 10),
                ("intelligence", 11), ("wisdom", 12), ("charisma", 13),
            )
        }
        skills = {}
        for row in range(16, min(45, len(rows))):
            skill_name = cell(row, 8)
            level = cell(row, 11)
            if skill_name and re.fullmatch(r"[+-]?\d+(?:\.0+)?", level):
                skill_level = self._coerce_int(level)
                if skill_level >= 0:
                    skills[skill_name.casefold()] = skill_level

        return self._normalize_character_data({
            "name": cell(1, 3),
            "level": self._coerce_int(cell(3, 2), 1),
            "class": cell(2, 3) or "Hero",
            "hp": self._coerce_int(cell(2, 32)),
            "ac": self._coerce_int(cell(5, 32), 10),
            "attack_bonus": self._coerce_int(cell(4, 32)),
            "attributes": attributes,
            "skills": skills,
            "system": "SWN",
        })

    def parse_cwn_native_google_sheet(self, rows):
        """Read the current multi-tab CWN sheet's Character tab."""
        def cell(row, column, default=""):
            try:
                return str(rows[row][column]).strip()
            except (IndexError, TypeError):
                return default

        attributes = {
            name: self._coerce_int(cell(row, 6))
            for name, row in (
                ("strength", 8), ("dexterity", 9), ("constitution", 10),
                ("intelligence", 11), ("wisdom", 12), ("charisma", 13),
            )
        }
        skills = {}
        for row in range(17, min(48, len(rows))):
            skill_name = cell(row, 1)
            level = cell(row, 7)
            if skill_name and re.fullmatch(r"[+-]?\d+(?:\.0+)?", level):
                skill_level = self._coerce_int(level)
                if skill_level >= 0:
                    skills[skill_name.casefold()] = skill_level

        return self._normalize_character_data({
            "name": cell(3, 1),
            "level": self._coerce_int(cell(5, 3), 1),
            "class": cell(5, 16) or "Operator",
            "hp": self._coerce_int(cell(4, 27)),
            "ac": self._coerce_int(cell(7, 50), 10),
            "attack_bonus": self._coerce_int(cell(14, 50)),
            "attributes": attributes,
            "skills": skills,
            "system": "CWN",
        })

    def parse_awn_google_sheet(self, csv_text):
        try:
            f = io.StringIO(csv_text)
            reader = list(csv.reader(f))

            first_cell = (reader[0][0] if reader and reader[0] else "").lower()
            if "cities without number" in first_cell:
                return self.parse_cwn_google_sheet(reader)
            if "stars without number" in first_cell or "worlds without number" in first_cell:
                return self.parse_labeled_google_sheet(reader)

            # Helper to get value safely
            def get_val(r, c, default=""):
                try: return reader[r][c].strip()
                except: return default

            # Detect if this is the AWN template
            # Row 2, Col 2 (B2) should be "Name" or similar
            if get_val(1, 1).lower() != "name":
                labeled_data, labeled_error = self.parse_labeled_google_sheet(reader)
                if not labeled_error:
                    return labeled_data, None
                return None, "This doesn't look like a supported character sheet (Missing 'Name' label in B2)."

            char_data = {
                'name': get_val(1, 3) or get_val(1, 4) or get_val(1, 5), # Merged cell D2:G2
                'level': int(get_val(3, 2) or 1),
                'hp': int(re.search(r'(\d+)', get_val(2, 33) or "0").group(1) if re.search(r'(\d+)', get_val(2, 33) or "") else 0), # AH3 often has "/ MaxHP"
                'ac': int(get_val(5, 33) or 10), # AH6 is AC
                'attack_bonus': int(get_val(4, 33) or 0), # AH5 is Attack Bonus
                'attributes': {
                    'strength': int(get_val(8, 10) or 0),
                    'dexterity': int(get_val(9, 10) or 0),
                    'constitution': int(get_val(10, 10) or 0),
                    'intelligence': int(get_val(11, 10) or 0),
                    'wisdom': int(get_val(12, 10) or 0),
                    'charisma': int(get_val(13, 10) or 0)
                },
                'skills': {},
                'weapons': [],
                'system': 'AWN'
            }

            # If name is still empty, use a fallback
            if not char_data['name']: char_data['name'] = "Unknown Survivor"

            # Parse Skills (Row 17 to 35, Col 9)
            for i in range(16, 35):
                s_name = get_val(i, 8).lower()
                s_val = get_val(i, 11)
                if s_name and s_val:
                    try: char_data['skills'][s_name] = int(s_val)
                    except: pass

            # Parse Weapons (Row 10 to 18, Col 22)
            for i in range(9, 17):
                w_name = get_val(i, 21)
                if w_name and w_name != "-":
                    char_data['weapons'].append({
                        'name': w_name,
                        'to_hit': int(get_val(i, 22).replace('+', '') or 0),
                        'damage': get_val(i, 23)
                    })

            return self._normalize_character_data(char_data)
        except Exception as e:
            return None, f"Parsing error: {str(e)}"

    def parse_labeled_google_sheet(self, reader):
        """Import common SWN/WWN sheets whose fields are arranged by labels.

        Community sheets frequently move cells while retaining labels such as
        Strength, Level, and Skills.  This deliberately avoids fixed offsets
        and only accepts a grid that has a character name plus character data.
        """
        def cell(row, column, default=""):
            try:
                return str(reader[row][column]).strip()
            except (IndexError, TypeError):
                return default

        def normalized(value):
            return re.sub(r"\s+", " ", str(value).strip().lower())

        def value_after(labels, *, numeric=False, lookahead=12):
            labels = {normalized(label) for label in (labels if isinstance(labels, (tuple, list, set)) else (labels,))}
            for row_index, row in enumerate(reader):
                for column_index, candidate in enumerate(row):
                    if normalized(candidate) not in labels:
                        continue
                    values = [cell(row_index, next_column) for next_column in range(column_index + 1, column_index + 1 + lookahead)]
                    values = [value for value in values if value]
                    if numeric:
                        for value in values:
                            if re.search(r"-?\d+", value):
                                return value
                    elif values:
                        return values[0]
                    for next_row in range(row_index + 1, min(row_index + 5, len(reader))):
                        values = [cell(next_row, next_column) for next_column in range(column_index, column_index + 4)]
                        values = [value for value in values if value]
                        if numeric:
                            for value in values:
                                if re.search(r"-?\d+", value):
                                    return value
                        elif values:
                            return values[0]
            return ""

        first_row = reader[0] if reader else []
        title = normalized(first_row[0]) if first_row else ""
        if "cities without number" in title:
            return self.parse_cwn_google_sheet(reader)

        name = value_after(("name", "character name", "pc name", "hero name"))
        if not name and "character sheet" in title:
            # Many Sheets templates put the character name in the cell beside
            # their merged title, including the supplied SWN template.
            name = next((str(value).strip() for value in first_row[1:] if str(value).strip()), "")

        attribute_labels = {
            "strength": "strength", "dexterity": "dexterity", "constitution": "constitution",
            "intelligence": "intelligence", "wisdom": "wisdom", "charisma": "charisma",
        }
        attributes = {
            field: self._coerce_int(value_after(label, numeric=True), 0)
            for label, field in attribute_labels.items()
        }
        found_attributes = sum(value != 0 for value in attributes.values())
        level = self._coerce_int(value_after("level", numeric=True), 1)

        if not name or (not found_attributes and not value_after(("hp", "hit points", "health"), numeric=True) and level == 1):
            return None, "This does not contain enough labeled character data to import."

        skills = {}
        for row_index, row in enumerate(reader):
            for skill_column, candidate in enumerate(row):
                if normalized(candidate) not in {"skills", "skill", "trained skills"}:
                    continue
                for skill_row in range(row_index + 1, min(row_index + 41, len(reader))):
                    skill_name = cell(skill_row, skill_column)
                    section_label = normalized(skill_name)
                    # The SWN template keeps Foci immediately after the skill
                    # rows.  Foci have numeric levels too, so treating the
                    # entire following block as skills mistakenly imported
                    # entries such as Specialist and Armsman as skills.
                    if section_label in {"foci", "focus", "psychic skills", "equipment", "weapons", "armor"}:
                        break
                    if not skill_name or section_label in {"skills", "unspent skill points"}:
                        continue
                    skill_value = next(
                        (cell(skill_row, value_column) for value_column in range(skill_column + 1, skill_column + 16)
                         if re.fullmatch(r"[+-]?\d+", cell(skill_row, value_column))),
                        "",
                    )
                    if skill_value:
                        skills[skill_name.lower()] = int(skill_value)
                break
            if skills:
                break

        system = "WWN" if "worlds without number" in title else "SWN"
        return self._normalize_character_data({
            "name": name,
            "level": level,
            "class": value_after(("class", "role", "archetype")) or value_after("background") or "Hero",
            "hp": self._coerce_int(value_after(("hp", "hit points", "health"), numeric=True), 0),
            "ac": self._coerce_int(value_after(("ac", "armor class", "defense"), numeric=True), 10),
            "attack_bonus": self._coerce_int(value_after(("attack bonus", "attack", "base attack"), numeric=True), 0),
            "attributes": attributes,
            "skills": skills,
            "weapons": [],
            "system": system,
        })

    def parse_cwn_google_sheet(self, reader):
        def get_val(r, c, default=""):
            try: return reader[r][c].strip()
            except: return default

        def row_values(r):
            try: return [str(cell).strip() for cell in reader[r]]
            except: return []

        def find_after(label, default=""):
            label = label.lower()
            for row in reader[:40]:
                for i, cell in enumerate(row):
                    text = str(cell).strip()
                    lower = text.lower()
                    if lower == label:
                        for value in row[i + 1:]:
                            value = str(value).strip()
                            if value:
                                return value
                    if lower.startswith(label + " "):
                        value = text[len(label):].strip()
                        if value:
                            return value
            return default

        def find_resource(label):
            label = label.lower()
            for row in reader[:40]:
                for i, cell in enumerate(row):
                    if str(cell).strip().lower() != label:
                        continue
                    values = [str(v).strip() for v in row[i + 1:i + 12] if str(v).strip()]
                    numbers = [self._coerce_int(v, None) for v in values]
                    numbers = [n for n in numbers if n is not None]
                    if len(numbers) >= 2:
                        return f"{numbers[0]}/{numbers[-1]}"
                    if len(numbers) == 1:
                        return str(numbers[0])
            return ""

        attributes = {}
        attr_labels = {
            "strength": "strength",
            "dexterity": "dexterity",
            "constitution": "constitution",
            "intelligence": "intelligence",
            "wisdom": "wisdom",
            "charisma": "charisma",
        }
        for r, row in enumerate(reader):
            for i, cell in enumerate(row):
                label = str(cell).strip().lower()
                if label in attr_labels:
                    modifier = get_val(r, i + 7) or get_val(r, i + 6) or "0"
                    attributes[attr_labels[label]] = self._coerce_int(modifier, 0)

        skills = {}
        skill_start = None
        for r, row in enumerate(reader):
            if any(str(cell).strip().lower() == "skills" for cell in row):
                skill_start = r + 1
                break
        if skill_start:
            for r in range(skill_start, min(skill_start + 30, len(reader))):
                name = get_val(r, 1).lower()
                if not name or name in {"funds", "weapons"}:
                    continue
                value = None
                for cell in row_values(r)[2:12]:
                    if re.fullmatch(r"[+-]?\d+", cell):
                        value = int(cell)
                if value is not None:
                    skills[name] = value

        weapons = []
        for r, row in enumerate(reader[:35]):
            for i, cell in enumerate(row):
                name = str(cell).strip()
                if not name or name.lower() in {"ranged weapons", "melee weapons", "armour"}:
                    continue
                if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", name):
                    continue
                if "/" in name or " ac" in name.lower():
                    continue
                damage = get_val(r, i + 5)
                if re.search(r"\d+d\d+", damage):
                    trauma = get_val(r, i + 14)
                    trauma_parts = [part.strip() for part in re.split(r"[;；]", trauma) if part.strip()]
                    weapons.append({
                        "name": name,
                        "to_hit": self._coerce_int(get_val(r, i + 12), 0),
                        "damage": damage,
                        "range": get_val(r, i + 7),
                        "trauma_die": trauma_parts[0] if trauma_parts else "",
                        "trauma_rating": trauma_parts[1] if len(trauma_parts) > 1 else "",
                        "trauma": trauma if len(trauma_parts) <= 1 else "",
                        "shock": get_val(r, i + 3) if "shock" in " ".join(row_values(max(r - 1, 0))).lower() else "",
                    })

        # Current CWN sheets place the character name in B2 without a nearby
        # "Name" label; older variants use B4 or a labeled field.
        character_name = find_after("name") or get_val(1, 1) or get_val(3, 1) or "Unknown Operator"
        char_data = {
            "name": character_name,
            "level": self._coerce_int(find_after("level"), 1),
            "class": find_after("background", "Operator"),
            "hp": self._coerce_int(find_after("current hp") or find_after("hp"), 0),
            "ac": self._coerce_int(find_after("ranged ac") or find_after("melee ac"), 10),
            "attack_bonus": self._coerce_int(find_after("attack bonus"), 0),
            "attributes": attributes,
            "skills": skills,
            "weapons": weapons,
            "strain": find_resource("system strain"),
            "stress": {
                "mental": find_resource("mental"),
                "physical": find_resource("physical"),
            },
            "system": "CWN",
        }
        return self._normalize_character_data(char_data)

    def parse_cwn_app_text(self, text, system):
        lines = text.split('\n')
        char_data = {'name': lines[0].strip(), 'level': 1, 'class': 'Expert', 'hp': 0, 'ac': 10, 'attack_bonus': 0, 'attributes': {}, 'skills': {}, 'weapons': [], 'system': system}
        try:
            normalized_text = re.sub(
                r'\s+(?=(?:HP|AC|AB|ATTRIBUTES|SAVING THROWS|SKILLS|FOCI|CONTACTS|EQUIPMENT)\s*:?)',
                '\n',
                text,
                flags=re.IGNORECASE,
            )
            lines = [line.strip() for line in normalized_text.splitlines() if line.strip()]
            char_data['name'] = re.sub(r'\s+\[(?:SWN|CWN|WWN|AWN)\].*$', '', lines[0], flags=re.IGNORECASE).strip()

            section = None
            for line in lines:
                upper = line.upper()
                for heading in ('ATTRIBUTES', 'SAVING THROWS', 'SKILLS', 'FOCI', 'CONTACTS', 'EQUIPMENT'):
                    if upper == heading or upper.startswith(heading + ' '):
                        section = heading
                        line = line[len(heading):].strip()
                        upper = line.upper()
                        break
                if not line:
                    continue
                if match := re.search(r'\bLevel\s+(\d+)\s+(.+?)(?:\s*\||$)', line, re.IGNORECASE):
                    char_data['level'] = int(match.group(1))
                    char_data['class'] = match.group(2).strip()
                if match := re.search(r'\bHP:\s*(\d+)', line, re.IGNORECASE):
                    char_data['hp'] = int(match.group(1))
                if match := re.search(r'\bAC:\s*(\d+)', line, re.IGNORECASE):
                    char_data['ac'] = int(match.group(1))
                if match := re.search(r'\b(?:AB|Attack Bonus):\s*\+?(-?\d+)', line, re.IGNORECASE):
                    char_data['attack_bonus'] = int(match.group(1))
                if section == 'SKILLS':
                    for skill_name, skill_value in re.findall(r'([A-Za-z][A-Za-z ]*?)-(-?\d+)(?=,|$)', line):
                        char_data['skills'][skill_name.strip()] = int(skill_value)

            return self._normalize_character_data(char_data)
        except Exception as e: return None, str(e)

async def setup(bot):
    await bot.add_cog(CharacterSheetCog(bot))

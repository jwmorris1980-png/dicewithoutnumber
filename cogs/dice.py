import discord
from discord import app_commands
from discord.ext import commands
import random
import re
import logging
import json
from services.assistant_actions import roll_presentation
from services.usage_hooks import track_usage

logger = logging.getLogger(__name__)

def roll_again_enabled(bot, user_id):
    db = getattr(bot, "db", None)
    return db is None or db.get_setting(f"user:{user_id}", "roll_again", "on") != "off"

async def dice_autocomplete_handler(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    """Autocomplete for dice expressions, providing common rolls and character-specific stats."""
    suggestions = []
    
    common_rolls = ["1d20", "2d6", "3d6", "1d8", "1d10", "1d12", "1d4", "1d100", "2d10", "4d6kh3", "3d6kh2"]
    for roll in common_rolls:
        if current.lower() in roll.lower():
            suggestions.append(app_commands.Choice(name=f"🎲 {roll}", value=roll))

    try:
        cog = interaction.client.get_cog("CharacterSheetCog")
        if cog:
            char_data = cog.bot.db.get_active_character(interaction.user.id)
            if char_data:
                if "weapons" in char_data:
                    for w in char_data["weapons"]:
                        w_name = w.get("name", "Unknown")
                        w_dmg = w.get("damage", "1d6")
                        label = f"⚔️ {w_name} ({w_dmg})"
                        if current.lower() in label.lower():
                            suggestions.append(app_commands.Choice(name=label, value=w_dmg))
                if "skills" in char_data:
                    for s_name, s_lvl in char_data["skills"].items():
                        label = f"📊 {s_name.capitalize()} (2d6+{s_lvl})"
                        val = f"2d6+{s_lvl}"
                        if current.lower() in label.lower():
                            suggestions.append(app_commands.Choice(name=label, value=val))
    except Exception:
        pass

    return suggestions[:25]

class RollAgainView(discord.ui.View):
    def __init__(self, cog, user_id, expression, comment, multiplier, hidden=False, modifier=0):
        super().__init__(timeout=900)
        self.cog, self.user_id = cog, user_id
        self.roll = (expression, comment, multiplier)
        self.hidden, self.modifier = hidden, modifier

    async def interaction_check(self, interaction):
        if interaction.user.id == self.user_id:
            return True
        await interaction.response.send_message("Only the original roller can use this button.", ephemeral=True)
        return False

    @discord.ui.button(label="Roll Again", style=discord.ButtonStyle.primary, emoji="🎲")
    async def again(self, interaction, button):
        if not roll_again_enabled(getattr(self.cog, "bot", None), self.user_id):
            await interaction.response.send_message("Roll Again is off for your account. Ask me to turn it on if you want it back.", ephemeral=True)
            return
        bot = getattr(self.cog, 'bot', None)
        await track_usage(bot, interaction, 'roll again')
        try:
            await interaction.response.defer(ephemeral=self.hidden, thinking=True)
            await self.cog._perform_roll(interaction, *self.roll, is_hidden=self.hidden, modifier=self.modifier)
        except Exception:
            await track_usage(bot, interaction, 'roll again', 'failed')
            raise
        await track_usage(bot, interaction, 'roll again', 'returned')


class SavedRollView(discord.ui.View):
    def __init__(self, cog, user_id, rolls):
        super().__init__(timeout=900)
        self.cog, self.user_id = cog, user_id
        self.rolls = dict(rolls)
        menu = discord.ui.Select(placeholder="Choose a saved roll", options=[
            discord.SelectOption(label=name, value=name, description=expr[:100])
            for name, expr in rolls.items()
        ])
        menu.callback = self.roll_selected
        self.add_item(menu)

    async def interaction_check(self, interaction):
        if interaction.user.id == self.user_id:
            return True
        await interaction.response.send_message("These saved rolls belong to another player.", ephemeral=True)
        return False

    async def roll_selected(self, interaction):
        name = interaction.data["values"][0]
        await interaction.response.defer(thinking=True)
        await self.cog._perform_roll(interaction, self.rolls[name], name, 1)


class DiceCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    def _saved_rolls(self, user_id):
        return json.loads(self.bot.db.get_setting(f"user:{user_id}", "saved_rolls", "{}"))

    def _natural_flavor(self, user_id, expression, details):
        if not getattr(self.bot, "db", None) or self.bot.db.get_setting(f"user:{user_id}", "roll_flavor", "off") != "on":
            return ""
        pools = re.findall(r"\d*d(\d+)(?:kh|kl|dh|dl|dr|k|d)?\d*", expression.lower())
        results = re.findall(r"\(([^()]*)\)", details)
        faces = []
        for sides, pool in zip(pools, results):
            if sides == "20":
                faces.extend(int(face.strip()) for face in pool.split(",") if face.strip().isdigit())
        lines = []
        if 20 in faces:
            lines.append("You are a legend")
        if 1 in faces:
            lines.append("The dice have chosen violence")
        return " | ".join(lines)

    @app_commands.command(name="saveroll", description="Save a personal roll, e.g. Pistol: 1d20+4.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def save_roll(self, interaction: discord.Interaction, name: str, expression: str):
        name = name.strip()
        expression = self._quick_die_expression(expression)
        expression = re.sub(r"\s+", "", expression).lower()
        if not name or len(name) > 50 or len(expression) > 100:
            await interaction.response.send_message("Use a name of 1–50 characters and an expression up to 100 characters.", ephemeral=True)
            return
        if not re.fullmatch(r"\d*d[1-9]\d*(?:(?:kh|kl|dl|dh|dr|k|d)\d+)?(?:[+-](?:\d*d[1-9]\d*(?:(?:kh|kl|dl|dh|dr|k|d)\d+)?|\d+))*", expression):
            await interaction.response.send_message("Use a dice expression such as 1d20+4 or 2d6+3.", ephemeral=True)
            return
        _, _, error, repeats, end = self.bot.dice_service.parse_and_roll(expression)
        if error or repeats > 20 or end != len(expression):
            await interaction.response.send_message("Use a valid dice expression without a comment, such as 2d6+3.", ephemeral=True)
            return
        rolls = self._saved_rolls(interaction.user.id)
        if name not in rolls and len(rolls) >= 25:
            await interaction.response.send_message("You can save 25 rolls. Remove one with /forgetroll first.", ephemeral=True)
            return
        rolls[name] = expression
        self.bot.db.set_setting(f"user:{interaction.user.id}", "saved_rolls", json.dumps(rolls))
        await interaction.response.send_message("Saved! Use /savedrolls to choose and roll it.", ephemeral=True)

    @app_commands.command(name="savedrolls", description="Choose one of your saved rolls and roll it.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def saved_rolls(self, interaction: discord.Interaction):
        rolls = self._saved_rolls(interaction.user.id)
        if not rolls:
            await interaction.response.send_message("No saved rolls yet. Use /saveroll with a name and expression.", ephemeral=True)
            return
        await interaction.response.send_message("Choose a roll below. The result will be posted in this channel.", view=SavedRollView(self, interaction.user.id, rolls), ephemeral=True)

    @app_commands.command(name="forgetroll", description="Remove one of your saved rolls by name.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def forget_roll(self, interaction: discord.Interaction, name: str):
        rolls = self._saved_rolls(interaction.user.id)
        if rolls.pop(name.strip(), None) is None:
            await interaction.response.send_message("No saved roll has that name.", ephemeral=True)
            return
        self.bot.db.set_setting(f"user:{interaction.user.id}", "saved_rolls", json.dumps(rolls))
        await interaction.response.send_message("Saved roll removed.", ephemeral=True)

    @staticmethod
    def _find_exact_named_value(values, requested_name):
        """Return an exact case-insensitive sheet value without guessing."""
        if not isinstance(values, dict):
            return None
        requested = " ".join(str(requested_name or "").strip().lower().split())
        for name, value in values.items():
            normalized = " ".join(str(name).strip().lower().split())
            if normalized == requested:
                return str(name), value
        return None

    def _normalize_iterations(self, expression):
        suffix_match = re.match(
            r"^(?P<expr>.+?)\s+(?P<count>\d+)\s+times?(?P<rest>\s+target\b.*)?$",
            expression,
            flags=re.IGNORECASE,
        )
        if suffix_match:
            rest = suffix_match.group("rest") or ""
            return f"{suffix_match.group('count')}x {suffix_match.group('expr')}{rest}"

        prefix_match = re.match(
            r"^(?P<count>\d+)\s+times?\s+(?P<expr>.+)$",
            expression,
            flags=re.IGNORECASE,
        )
        if prefix_match:
            return f"{prefix_match.group('count')}x {prefix_match.group('expr')}"

        return expression

    @staticmethod
    def _quick_die_expression(expression):
        expression = str(expression or "").strip()
        if re.fullmatch(r"\d+(?:\s*[+-]\s*\d+)?", expression):
            return "1d" + re.sub(r"\s+", "", expression)
        return expression

    def _extract_target(self, expression):
        match = re.search(
            r"\btarget\s+(?:(?P<direction1>high|higher|over|above|low|lower|under|below)\s+)?(?P<number>-?\d+)(?:\s+(?P<direction2>high|higher|over|above|low|lower|under|below))?\b",
            expression,
            flags=re.IGNORECASE,
        )
        if not match:
            return expression, None, "high"
        target = int(match.group("number"))
        direction_word = (match.group("direction1") or match.group("direction2") or "high").lower()
        direction = "low" if direction_word in {"low", "lower", "under", "below"} else "high"
        cleaned = (expression[:match.start()] + expression[match.end():]).strip()
        cleaned = re.sub(r"\s{2,}", " ", cleaned)
        return cleaned, target, direction

    def _format_target_result(self, total, target, direction="high"):
        if target is None:
            return ""
        success = total <= target if direction == "low" else total >= target
        label = "low target" if direction == "low" else "target"
        outcome = "Success" if success else "Failure"
        return f" vs {label} **{target}**: **{outcome}**"

    @app_commands.command(name="roll", description="Roll a dice expression (e.g. 1d20+5, 2d6+1d4, 4d6kh3)")
    @app_commands.describe(expression="Dice expression; add adv or dis for advantage/disadvantage, e.g. 1d20+5 adv",comment="Optional comment", multiplier="Repeat roll", modifier="Bonus or penalty added to each roll")
    async def roll_slash(self, interaction: discord.Interaction, expression: str, modifier: int = 0, comment: str = None, multiplier: int = 1):
        if not interaction.response.is_done(): await interaction.response.defer()
        await self._perform_roll(interaction, expression, comment, multiplier, modifier=modifier)

    @app_commands.command(name="d", description="Quick roll: enter 20+2 for 1d20+2.")
    @app_commands.describe(expression="Die sides and modifier, e.g. 20+2", threshold="Target number for success", roll_under="Succeed at or below the threshold instead")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def die_slash(self, interaction: discord.Interaction, expression: str, threshold: int = None, roll_under: bool = False):
        if not interaction.response.is_done(): await interaction.response.defer()
        expression = self._quick_die_expression(expression)
        if threshold is not None:
            expression, _, _ = self._extract_target(expression)
            expression += f" target {'low ' if roll_under else ''}{threshold}"
        await self._perform_roll(interaction, expression, None, 1)

    @commands.command(name="roll", aliases=["r"], help="Roll dice. Usage: !roll 1d20+5, !roll 1d20+5 adv, !roll 3x 2d6")
    async def roll_prefix(self, ctx, *, expression: str):
        await self._perform_roll(ctx, expression, None, 1)

    @app_commands.command(name="gmroll", description="Perform a hidden GM roll (only visible to you).")
    @app_commands.describe(expression="Dice expression", comment="Optional comment", multiplier="Repeat roll")
    async def gmroll_slash(self, interaction: discord.Interaction, expression: str, comment: str = None, multiplier: int = 1):
        if not interaction.response.is_done(): await interaction.response.defer(ephemeral=True)
        await self._perform_roll(interaction, expression, comment, multiplier, is_hidden=True)

    @commands.command(name="gmroll", aliases=["gr"], help="Hidden GM roll. Usage: !gmroll 1d20+5 (sent via DM)")
    async def gmroll_prefix(self, ctx, *, expression: str):
        await self._perform_roll(ctx, expression, None, 1, is_hidden=True)

    async def _perform_roll(self, target, expression, comment, multiplier, is_hidden=False, modifier=0, targeting=False):
        from services.channel_game import initiative_request, initiative_expression, selected_game
        initiative_bonus = initiative_request(expression)
        if initiative_bonus is not None:
            try:
                expression, label = initiative_expression(selected_game(self.bot.db, target), initiative_bonus)
            except ValueError as exc:
                send = target.followup.send if isinstance(target, discord.Interaction) else target.send
                await send(str(exc))
                return
            comment = comment or label
        original_expression = expression
        is_int = isinstance(target, discord.Interaction)
        user = target.user if is_int else target.author
        # Optional "adv" / "dis" keyword: a single d20 becomes 2d20 keep highest / lowest.
        from services.roll_mode import extract_mode, apply_mode
        expression, roll_mode = extract_mode(expression)
        expression = apply_mode(expression, roll_mode)
        if modifier:
            expression = f"{expression}{modifier:+d}"
        expression = self._normalize_iterations(expression)
        expression, target_number, target_direction = self._extract_target(expression)
        
        # Support comma-separated multi-rolls: !roll 1d20+5 Attack, 1d8+2 Damage
        sub_expressions = [s.strip() for s in expression.split(',')]
        
        if len(sub_expressions) > 5:
            send = target.followup.send if is_int else target.send
            await send("❌ Too many separate expressions! Max 5 per message.")
            return

        all_results_msg = ""
        apply_parts = []  # single rolls, for the "Apply to…" button
        animation_parts = []  # up to 3 single rolls (e.g. to hit + damage) for the rolling-dice scene

        for sub_expr in sub_expressions:
            # Initial parse to check for in-string multiples and errors
            _, _, err, in_string_repeats, end_idx = self.bot.dice_service.parse_and_roll(sub_expr)
            if err:
                all_results_msg += f"❌ `{sub_expr}`: {err}\n"
                continue

            repeat_match = re.match(r"^(?P<prefix>\d+\s*[x#]\s*)(?P<inner>.*)$", sub_expr)
            display_expr = repeat_match.group("inner") if repeat_match else sub_expr

            # Extract comment if not provided
            actual_comment = comment
            if not actual_comment:
                raw_comment = display_expr[end_idx:].strip()
                if raw_comment:
                    actual_comment = raw_comment

            total_executions = multiplier * in_string_repeats
            if total_executions > 20:
                all_results_msg += f"❌ `{sub_expr}`: Too many repeats!\n"
                continue

            dice_part = display_expr[:end_idx].strip()
            if repeat_match:
                dice_part = f"{in_string_repeats}x {dice_part}"
            header = f"🎲 **{dice_part}**"
            if actual_comment: header += f" *({actual_comment})*"
            
            msg = f"{header}\n"
            total_sum = 0
            for i in range(total_executions):
                total, details, _, _, _ = self.bot.dice_service.parse_and_roll(sub_expr)
                line = f"↳ Roll {i+1}: {details} = **{total}**\n" if total_executions > 1 else f"↳ Result: {details} = **{total}**\n"
                if target_number is not None:
                    line = line.rstrip() + self._format_target_result(total, target_number, target_direction) + "\n"
                flavor = self._natural_flavor(user.id, sub_expr, details)
                if flavor:
                    line += f"_{flavor}_\n"
                msg += line
                total_sum += total
                
            if total_executions > 1: msg += f"↳ **Grand Total:** {total_sum}\n"
            elif total_executions == 1:
                if len(animation_parts) < 3:
                    die = re.search(r"d(\d+)", display_expr[:end_idx], re.I)
                    if die:
                        pool = re.search(r"\(([^()]*)\)", details)
                        faces = []  # [(value, kept)]; dropped dice are written ~~like this~~
                        for item in (pool.group(1).split(",") if pool else []):
                            number = re.search(r"\d+", item)
                            if number:
                                faces.append((int(number.group()), "~~" not in item))
                        natural = next((v for v, kept in faces if kept), None)
                        raw_text = display_expr[end_idx:].strip()
                        animation_parts.append({"label": actual_comment or raw_text,
                                                "kind_text": f"{actual_comment or ''} {raw_text}",
                                                "sides": int(die.group(1)), "faces": faces,
                                                "total": total_sum, "natural": natural})
                raw_label = display_expr[end_idx:].strip()
                apply_parts.append({"text": f"{actual_comment or ''} {raw_label}", "label": actual_comment or raw_label,
                                    "total": total_sum, "details": details, "dice": display_expr[:end_idx]})
            all_results_msg += msg + "\n"

        display_name = discord.utils.escape_markdown(
            getattr(user, "display_name", getattr(user, "name", "Player"))
        )
        final_msg = f"**{display_name} rolled:**\n{all_results_msg.strip()}"
        
        send = target.followup.send if is_int else target.send
        # Roll output should never ping users or roles, including mentions in comments.
        kwargs = {"allowed_mentions": discord.AllowedMentions.none()}
        # Only attach the Roll Again button when it's on; slash-command followups reject view=None.
        if roll_again_enabled(self.bot, user.id):
            kwargs["view"] = RollAgainView(self, user.id, original_expression, comment, multiplier, is_hidden, modifier)
        guild_id = target.guild_id if is_int else getattr(getattr(target, "guild", None), "id", None)
        channel_id = target.channel_id if is_int else getattr(getattr(target, "channel", None), "id", None)
        if targeting and not is_hidden and guild_id and channel_id:
            from services.spell_targets import summarize, apply_view
            # targeting is True or the clicked panel button's label (which can carry a spell's save DC).
            summary = summarize(apply_parts, targeting if isinstance(targeting, str) else "")
            if summary:
                kwargs["view"] = apply_view(self.bot, user.id, guild_id, channel_id, summary, view=kwargs.get("view"))

        if is_hidden:
            if is_int:
                kwargs['ephemeral'] = True
                final_msg = f"🕵️ **GM Roll by {display_name}**\n{all_results_msg.strip()}"
            else:
                try:
                    await target.message.delete()
                except:
                    pass
                final_msg = f"🕵️ **GM Roll by {display_name}**\n|| {all_results_msg.strip()} ||\n_*(Note: Discord only allows 'hidden windows' for Slash Commands! Use `/gmroll` next time!)*_"

        final_msg, presentation = roll_presentation(
            getattr(self.bot, "db", None), user.id, final_msg, hidden=is_hidden and not is_int)
        kwargs.update(presentation)
        db = getattr(self.bot, "db", None)
        # roll_animation: "on" (wide, every die rolls across), "small" (one die in the corner) or "off".
        animation_mode = "on" if db is None else db.get_setting(f"user:{user.id}", "roll_animation", "on")
        if animation_parts and animation_mode != "off" and not (is_hidden and not is_int):
            try:
                import asyncio
                import io
                from services.dice_animation import roll_gif, roll_scene, scene_title
                first = animation_parts[0]
                if animation_mode == "small":
                    gif = await asyncio.to_thread(roll_gif, first["sides"], first["total"], first["natural"])
                else:
                    # To hit and damage (or any parts of one roll) each get their own labelled section.
                    title = scene_title(first["label"])
                    try:
                        # Real 3D dice (needs numpy); the flat version is the fallback.
                        from services.dice3d import roll_scene_3d
                        gif = await asyncio.to_thread(roll_scene_3d, animation_parts, title)
                    except ImportError:
                        gif = await asyncio.to_thread(roll_scene, animation_parts, title)
                embed = kwargs.get("embed")
                if embed is None and final_msg and len(final_msg) <= 4096:
                    embed, final_msg = discord.Embed(description=final_msg, color=discord.Color.blurple()), None
                if embed is not None:
                    if animation_mode == "small":
                        embed.set_thumbnail(url="attachment://roll.gif")
                    else:
                        embed.set_image(url="attachment://roll.gif")
                    kwargs["embed"] = embed
                    kwargs["file"] = discord.File(io.BytesIO(gif), filename="roll.gif")
            except Exception:
                logging.getLogger(__name__).exception("Dice animation failed; sending the roll without it")
        await send(final_msg, **kwargs)


    @app_commands.command(name="multiroll")
    async def multiroll_slash(self, interaction: discord.Interaction, times: int, expression: str, comment: str = None):
        if not interaction.response.is_done(): await interaction.response.defer()
        await self._perform_roll(interaction, expression, comment, times)

    @commands.command(name="multiroll", aliases=["rr"])
    async def multiroll_prefix(self, ctx, times: int, expression: str, *, comment: str = None):
        await self._perform_roll(ctx, expression, comment, times)

    @app_commands.command(name="skill")
    async def skill_slash(self, interaction: discord.Interaction, name: str, attribute: str = None, bonus: int = 0):
        sheet_cog = self.bot.get_cog('CharacterSheetCog')
        char_data = await sheet_cog.get_active_character_data(interaction)
        if not char_data: return
        if not interaction.response.is_done(): await interaction.response.defer()
        await self._perform_skill(interaction, char_data, name, attribute, bonus)

    @commands.command(name="skill")
    async def skill_prefix(self, ctx, name: str, attribute: str = None, bonus: int = 0):
        sheet_cog = self.bot.get_cog('CharacterSheetCog')
        char_data = await sheet_cog.get_active_character_data(ctx)
        if char_data:
            await self._perform_skill(ctx, char_data, name, attribute, bonus)

    async def _perform_skill(self, target, char_data, name, attribute, bonus):
        is_int = isinstance(target, discord.Interaction)
        user = target.user if is_int else target.author

        skills = char_data.get('skills', {})
        matched_skill = self._find_exact_named_value(skills, name)
        if not matched_skill:
            if skills:
                available = ", ".join(sorted(str(skill) for skill in skills))
                message = (
                    f"I could not find the skill `{name}` on **{char_data['name']}**. "
                    "I will not guess or use a different skill.\n"
                    f"Skills on this sheet: {available[:1400]}"
                )
            else:
                message = (
                    f"**{char_data['name']}** has no skill values in the imported sheet, so I cannot "
                    f"safely roll `{name}`. I will not guess or automatically use `-1`.\n"
                    "Please re-import a sheet that includes its skills, or send "
                    "`ticket imported sheet has no skills` so we can fix the importer."
                )
            send = target.followup.send if is_int else target.send
            await send(message)
            return

        skill_name, skill_val = matched_skill
        try:
            skill_val = int(skill_val)
        except (TypeError, ValueError):
            send = target.followup.send if is_int else target.send
            await send(
                f"The imported value for `{skill_name}` on **{char_data['name']}** is not a valid "
                "number. I will not guess. Please send `ticket invalid skill value`."
            )
            return

        total_mod = bonus
        total_mod += skill_val
        if attribute:
            matched_attribute = self._find_exact_named_value(char_data.get('attributes', {}), attribute)
            if not matched_attribute:
                send = target.followup.send if is_int else target.send
                await send(
                    f"I could not find the attribute `{attribute}` on **{char_data['name']}**. "
                    "I will not guess or substitute another attribute."
                )
                return
            try:
                total_mod += int(matched_attribute[1])
            except (TypeError, ValueError):
                send = target.followup.send if is_int else target.send
                await send(
                    f"The imported value for `{matched_attribute[0]}` is not a valid number. "
                    "I will not guess."
                )
                return
            
        expression = f"2d6{total_mod:+d}"
        total, details, err, _, _ = self.bot.dice_service.parse_and_roll(expression)
        
        embed = discord.Embed(title=f"📊 Skill Check: {name.capitalize()}", color=discord.Color.green())
        embed.add_field(name="Result", value=f"**{total}**", inline=True)
        embed.add_field(name="Details", value=f"{details} = {total}", inline=False)
        embed.set_footer(text=f"Playing as {char_data['name']} | Rolled by {user.display_name}")
        
        send = target.followup.send if is_int else target.send
        await send(embed=embed)

    @app_commands.command(name="attack")
    async def attack_slash(self, interaction: discord.Interaction, weapon: str = None, bonus: int = 0):
        sheet_cog = self.bot.get_cog('CharacterSheetCog')
        char_data = await sheet_cog.get_active_character_data(interaction)
        if not char_data: return
        if not interaction.response.is_done(): await interaction.response.defer()
        await self._perform_attack(interaction, char_data, weapon, bonus)

    @commands.command(name="attack")
    async def attack_prefix(self, ctx, weapon: str = None, bonus: int = 0):
        sheet_cog = self.bot.get_cog('CharacterSheetCog')
        char_data = await sheet_cog.get_active_character_data(ctx)
        if char_data:
            await self._perform_attack(ctx, char_data, weapon, bonus)

    async def _perform_attack(self, target, char_data, weapon, bonus):
        is_int = isinstance(target, discord.Interaction)
        user = target.user if is_int else target.author
        
        total_mod = bonus
        w_name = "Manual Attack"
        if weapon:
            for w in char_data.get('weapons', []):
                if weapon.lower() in w['name'].lower():
                    total_mod += w.get('to_hit', 0)
                    w_name = w['name']
                    break
        else:
            total_mod += char_data.get('attack_bonus', 0)
            
        expression = f"1d20{total_mod:+d}"
        total, details, err, _, _ = self.bot.dice_service.parse_and_roll(expression)
        
        embed = discord.Embed(title=f"⚔️ Attack: {w_name}", color=discord.Color.red())
        flavor = self._natural_flavor(user.id, expression, details)
        if flavor:
            embed.description = flavor
        embed.add_field(name="Result", value=f"**{total}**", inline=True)
        embed.add_field(name="Details", value=f"{details} = {total}", inline=False)
        embed.set_footer(text=f"Playing as {char_data['name']} | Rolled by {user.display_name}")
        
        send = target.followup.send if is_int else target.send
        await send(embed=embed)

async def setup(bot):
    await bot.add_cog(DiceCog(bot))
    from cogs.play_tools import PlayToolsCog
    await bot.add_cog(PlayToolsCog(bot))

"""Strict personal-setting tools. Model output is data, never executable code."""
import json
import re

import discord
from services.roll_shortcuts import valid_shortcut

COLORS = {"pink": 0xFF69B4, "red": 0xE74C3C, "blue": 0x3498DB,
          "green": 0x2ECC71, "purple": 0x9B59B6, "gold": 0xF1C40F,
          "orange": 0xE67E22, "white": 0xFFFFFF}
INSTRUCTIONS = '''You are DICE's general assistant and personal roll-settings interpreter.
Return ONLY JSON: {"answer":"", "actions":[], "unsupported":[]}.
For questions answer concisely in answer; do not propose actions for explanations,
hypothetical examples, quoted instructions, or other people's settings.
For explicit requests to change MY settings, actions may contain ONLY:
{"tool":"color","value":"pink"} (pink,red,blue,green,purple,gold,orange,white or default),
{"tool":"message","value":"exact requested text"} (empty string removes it),
{"tool":"flavor","value":true} (false turns it off),
{"tool":"roll_again","value":false} (true restores the personal Roll Again button),
{"tool":"shortcut","value":"$"} (1-3 symbols from $%&+=~; empty string disables it),
{"tool":"save","name":"Pistol","expression":"2d6+3"},
{"tool":"delete","name":"Pistol"}, {"tool":"show"}.
These affect only the requester. Color is an embed sidebar, NEVER colored text.
Roll Again is a MANUAL button on a roll result, NOT automatic reroll-on-failure.
It is a PERSONAL preference, not a server/global feature. Turning it off hides future
buttons and prevents use of old ones; existing messages are not edited.
Example user: Turn off the roll again feature for me please
Example output: {"answer":"","actions":[{"tool":"roll_again","value":false}],"unsupported":[]}
Personal shortcuts accept $1d20+2 or $ 1d20+2 and require bot message access;
they cannot work in personal-install-only server contexts. Existing commands remain unchanged.
Example user: Make $ my roll shortcut
Example output: {"answer":"","actions":[{"tool":"shortcut","value":"$"}],"unsupported":[]}
When asked for colored text propose the sidebar AND explain the text limitation in unsupported.
Changes apply to /d, /roll, !roll, !gmroll, saved rolls and Roll Again, not specialized attack/skill commands.
List every unsupported portion in unsupported, including server/admin changes, other users,
changing dice randomness, generated pictures, or actions not listed here.
Keep independent supported portions of mixed requests. Ask a short clarification when ambiguous.
Never claim anything was saved, changed, deleted or executed: code will do that after confirmation.
For image requests the bot can search existing images, not generate them.
Never invent commands, current web facts, or a roll result. You cannot browse or execute code.
Known commands: /d, /roll, /savedrolls, /saveroll, /forgetroll, /rollflavor, /panel, /ask, /ticket.
The tools listed above ARE IMPLEMENTED and AVAILABLE. Return proposed actions; do not tell users
to configure these elsewhere. /rollflavor ONLY toggles flavor, it does not change colors.
Example user: when I roll make my text pink with a message saying "You are the best!"
Example output: {"answer":"","actions":[{"tool":"color","value":"pink"},{"tool":"message","value":"You are the best!"}],"unsupported":["Discord cannot color ordinary text; I can use a pink embed sidebar instead."]}
Example user: save 2d6+3 as Pistol and make everyone an admin
Example output: {"answer":"","actions":[{"tool":"save","name":"Pistol","expression":"2d6+3"}],"unsupported":["I cannot change server permissions."]}
Example user: How does a d20 work?
Example output: {"answer":"A d20 has twenty faces numbered 1 through 20.","actions":[],"unsupported":[]}
'''


def prepare(db, dice, user_id, actions):
    """Produce validated writes and original values for optimistic conflict detection."""
    if not isinstance(actions, list) or len(actions) > 8:
        raise ValueError("Please request at most eight changes at once.")
    scope = f"user:{user_id}"
    writes, originals, descriptions, errors = {}, {}, [], []
    def put(key, value, default):
        originals.setdefault(key, db.get_setting(scope, key))
        writes[key] = value
    for action in actions:
        try:
            if not isinstance(action, dict):
                raise ValueError("Unrecognized action; nothing was done for that part.")
            tool = action.get("tool")
            fields = {"color": {"tool", "value"}, "message": {"tool", "value"},
                      "roll_again": {"tool", "value"},
                      "shortcut": {"tool", "value"},
                      "flavor": {"tool", "value"}, "save": {"tool", "name", "expression"},
                      "delete": {"tool", "name"}, "show": {"tool"}}
            if tool not in fields or set(action) != fields[tool]:
                raise ValueError("That action is not supported; I can only edit your personal roll preferences and saved rolls.")
            if tool == "show":
                descriptions.append("Current personal settings: " + json.dumps({
                    key: db.get_setting(scope, key, default) for key, default in
                    (("roll_color", "default"), ("roll_message", ""), ("roll_flavor", "off"), ("saved_rolls", "{}"), ("roll_shortcut", ""), ("roll_again", "on"))}))
            elif tool == "roll_again":
                if type(action["value"]) is not bool:
                    raise ValueError("Roll Again must be on or off.")
                value = "on" if action["value"] else "off"
                put("roll_again", value, "on")
                descriptions.append(f"Your Roll Again button: {value}. This affects only your rolls; old messages are not edited.")
            elif tool == "shortcut":
                value = action["value"]
                if not valid_shortcut(value):
                    raise ValueError("Choose 1–3 symbols from $ % & + = ~. ! ? / are reserved. An empty shortcut disables it.")
                put("roll_shortcut", value, "")
                descriptions.append(f"Personal roll shortcut: {value or 'disabled'}. Existing commands stay available. Requires a server-installed bot with message access; not personal-install-only servers.")
            elif tool == "color":
                value = action["value"]
                if not isinstance(value, str) or value not in {*COLORS, "default"}:
                    raise ValueError("Supported sidebar colors: " + ", ".join(COLORS) + ", default.")
                put("roll_color", value, "default")
                descriptions.append(f"Roll sidebar: {value}. Discord cannot color ordinary message text.")
            elif tool == "message":
                value = action["value"]
                if not isinstance(value, str) or len(value) > 200:
                    raise ValueError("The custom roll message must be at most 200 characters.")
                put("roll_message", value, "")
                descriptions.append("Roll message: " + (discord.utils.escape_markdown(value) or "removed"))
            elif tool == "flavor":
                if type(action["value"]) is not bool:
                    raise ValueError("Flavor must be on or off.")
                value = "on" if action["value"] else "off"
                put("roll_flavor", value, "off")
                descriptions.append(f"Natural d20 flavor: {value}.")
            else:
                name = action["name"]
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 50:
                    raise ValueError("Saved roll names must be 1–50 characters.")
                name = name.strip()
                raw = writes.get("saved_rolls", db.get_setting(scope, "saved_rolls", "{}"))
                rolls = json.loads(raw)
                if tool == "delete":
                    if name not in rolls:
                        raise ValueError(f"No saved roll named {name} exists.")
                    del rolls[name]
                    descriptions.append(f"Remove saved roll: {name}.")
                else:
                    expr = action["expression"]
                    if not isinstance(expr, str) or len(expr) > 100:
                        raise ValueError("Use a dice expression up to 100 characters.")
                    from cogs.dice import DiceCog
                    expr = re.sub(r"\s+", "", DiceCog._quick_die_expression(expr)).lower()
                    if not re.fullmatch(r"\d*d[1-9]\d*(?:(?:kh|kl|dl|dh|dr|k|d)\d+)?(?:[+-](?:\d*d[1-9]\d*(?:(?:kh|kl|dl|dh|dr|k|d)\d+)?|\d+))*", expr):
                        raise ValueError("Use a valid dice expression such as 2d6+3.")
                    _, _, error, repeats, end = dice.parse_and_roll(expr)
                    if error or repeats > 20 or end != len(expr):
                        raise ValueError("That dice expression is invalid or exceeds roll limits.")
                    if name not in rolls and len(rolls) >= 25:
                        raise ValueError("You already have 25 saved rolls.")
                    rolls[name] = expr
                    descriptions.append(f"Save {name}: {expr}.")
                put("saved_rolls", json.dumps(rolls), "{}")
        except (ValueError, TypeError) as exc:
            errors.append(str(exc))
    return writes, originals, descriptions, errors


class ConfirmSettings(discord.ui.View):
    def __init__(self, db, user_id, writes, originals):
        super().__init__(timeout=180)
        self.db, self.user_id = db, user_id
        self.writes, self.originals = writes, originals
        self.used = False

    async def interaction_check(self, interaction):
        if interaction.user.id == self.user_id:
            return True
        await interaction.response.send_message("Only the requester can confirm these changes.", ephemeral=True)
        return False

    @discord.ui.button(label="Apply my changes", style=discord.ButtonStyle.primary)
    async def apply(self, interaction, button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("These are not your settings.", ephemeral=True)
            return
        if self.used:
            await interaction.response.send_message("This request has already been handled.", ephemeral=True)
            return
        self.used = True
        scope = f"user:{self.user_id}"
        saved = []
        try:
            if any(self.db.get_setting(scope, key) != old for key, old in self.originals.items()):
                message = "Your settings changed since this preview. Please ask again; nothing was saved."
            else:
                for key, value in self.writes.items():
                    self.db.set_setting(scope, key, value)
                    if self.db.get_setting(scope, key) != value:
                        raise RuntimeError("Read-back failed")
                    saved.append(key)
                message = "Saved and verified your personal settings: " + ", ".join(saved) + "."
        except Exception:
            message = "Could not verify all changes. Verified: " + (", ".join(saved) or "none") + ". Please ask to show your settings before retrying."
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content=message, view=self, allowed_mentions=discord.AllowedMentions.none())
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("These are not your settings.", ephemeral=True)
            return
        self.used = True
        await interaction.response.edit_message(content="Cancelled. Nothing changed.", view=None)
        self.stop()


def roll_presentation(db, user_id, content, hidden=False):
    if db is None:
        return content, {}
    scope = f"user:{user_id}"
    color = db.get_setting(scope, "roll_color", "default")
    message = db.get_setting(scope, "roll_message", "")
    if isinstance(message, str) and message:
        message = discord.utils.escape_markdown(message[:200])
        content += "\n" + (f"||{message}||" if hidden else message)
    if isinstance(color, str) and color in COLORS and len(content) <= 4096:
        return None, {"embed": discord.Embed(description=content, color=COLORS[color])}
    return content, {}

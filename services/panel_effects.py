"""Player-targeted sheet effects within a Discord game channel."""
import re
import discord


def effect_scope(channel, user, name):
    return f'panel-effects:{channel}:{user}:{name}'


def active_effects(db, channel, user, name):
    with db._get_connection() as conn:
        return dict(conn.execute('SELECT setting_key, setting_value FROM settings WHERE target_id=?',
                                 (effect_scope(channel, user, name),)))


def ally_effect(name, details):
    if name == "Bear's Strength":
        return True
    target = re.search(r'(?im)^Target:\s*([^\n]+)', details)
    return bool(target and re.search(r'\b(allies|ally)\b', target[1], re.I))


def game_players(db, channel):
    with db._get_connection() as conn:
        return list(conn.execute("""SELECT b.user_id, b.character_name FROM character_bindings b
            JOIN characters c ON c.user_id=b.user_id AND c.character_name=b.character_name
            WHERE b.target_type='channel' AND b.target_id=? ORDER BY b.character_name, b.user_id""", (str(channel),)))


class EffectTargets(discord.ui.View):
    def __init__(self, panel, name, details, page=0):
        super().__init__(timeout=180)
        self.panel, self.name, self.details = panel, name, details
        players = game_players(panel.trial.bot.db, panel.trial.channel_id)
        target = re.search(r'(?im)^Target:\s*([^\n]+)', details)
        if name != "Bear's Strength" and target and not re.search(r'\byou(?:rself)?\b', target[1], re.I):
            players = [(uid, character) for uid, character in players if int(uid) != panel.user_id]
        for uid, character in players[page*20:page*20+20]:
            guild = panel.trial.bot.get_guild(panel.trial.guild_id)
            member = guild.get_member(int(uid)) if guild else None
            label = f'{character} ({member.display_name if member else uid})'
            button = discord.ui.Button(label=label[:80])
            async def choose(interaction, uid=uid, character=character):
                if not await panel.interaction_check(interaction):
                    return
                db = panel.trial.bot.db
                if (uid, character) not in game_players(db, interaction.channel_id):
                    await interaction.response.edit_message(content='That character has left this game. Choose the ability again.', view=None)
                    return
                db.set_setting(effect_scope(interaction.channel_id, uid, character), name, details)
                await interaction.response.edit_message(content=f'Applied **{discord.utils.escape_markdown(name)}** to **{discord.utils.escape_markdown(character)}**.', view=None)
                self.stop()
            button.callback = choose
            self.add_item(button)
        for label, destination in [('Previous',page-1),('Next',page+1)]:
            if 0 <= destination and destination*20 < len(players):
                button = discord.ui.Button(label=label,row=4)
                async def navigate(interaction, destination=destination):
                    if await panel.interaction_check(interaction):
                        await interaction.response.edit_message(view=EffectTargets(panel,name,details,destination))
                button.callback = navigate
                self.add_item(button)

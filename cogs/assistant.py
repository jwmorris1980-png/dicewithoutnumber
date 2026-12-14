import asyncio
import json
import os
import re
from urllib.parse import quote_plus

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from services.assistant_actions import INSTRUCTIONS, ConfirmSettings, prepare
from services.rules_assistant import RulesAssistant


class AssistantCog(commands.Cog):
    """Local, non-billed help assistant backed by Ollama."""

    def __init__(self, bot):
        self.bot = bot
        self.url = os.getenv("LOCAL_AI_URL", "http://127.0.0.1:11434/api/generate")
        self.model = os.getenv("DICE_ASSISTANT_MODEL", os.getenv("LOCAL_AI_MODEL", "qwen3.5:4b"))
        self.rules_assistant = RulesAssistant(bot)

    def _generation_payload(self, prompt):
        return {
            "model": self.model, "prompt": prompt, "stream": False,
            "think": False,
            "options": {"num_ctx": 4096, "num_predict": 450},
        }

    def _user_id(self, target):
        return target.user.id if isinstance(target, discord.Interaction) else target.author.id

    def _is_enabled(self, target):
        value = self.bot.db.get_setting(f"user:{self._user_id(target)}", "feature:local_assistant")
        return value == "on"

    @staticmethod
    def _separate_image_request(question):
        # Keep the settings text out of the image query, and the already handled
        # search out of the language model's unsupported-action assessment.
        match = re.search(
            r"\b(?:find|show|search(?:\s+for)?|get|send)\s+"
            r"[^\n;]*?\b(?:pictures?|images?|photos?|artwork|illustrations?)\b"
            r"[^\n;]*?(?=\s+and\s+(?:make|save|change|set|turn|remove|delete)\b|[\n;]|$)",
            question, re.I)
        if not match:
            return question, None
        remaining = (question[:match.start()] + " " + question[match.end():]).strip()
        remaining = re.sub(r"\band\s*$|^and\b", "", remaining, flags=re.I).strip(" ;\n")
        return remaining, match.group(0)

    def _asset_request(self, question):
        text = " ".join(str(question or "").lower().split())
        has_request = any(word in text for word in ("find", "search", "show", "see", "get", "send", "want", "need", "looking"))
        if not has_request:
            return None
        if any(word in text for word in ("image", "picture", "photo", "artwork", "illustration")):
            query = re.sub(r"^(?:please\s+)?(?:can\s+(?:you|i)\s+|could\s+you\s+)?", "", text)
            query = re.sub(r"\b(?:find|search|show|send|get|see|me|please|a|an|of|for|some|images?|pictures?|photos?|artwork|illustrations?)\b", " ", query)
            return "google_image", " ".join(query.split()).strip(".!?")
        if "portrait" in text or "headshot" in text:
            kind = "portrait"
            text = re.sub(r"\b(?:character\s+)?(?:portrait|headshot)s?\b", " ", text)
            default_query = "adventurer"
        elif self._is_rpg_map_request(text):
            kind = "map"
            text = re.sub(
                r"\b(?:battle\s*)?maps?\b|\bbattlemaps?\b|\b(?:image|picture|photo|artwork|illustration)s?\b",
                " ",
                text,
            )
            default_query = ""
        elif any(word in text for word in ("image", "picture", "photo", "artwork", "illustration")):
            kind = "google_image"
            text = re.sub(r"\b(?:image|picture|photo|artwork|illustration)s?\b", " ", text)
            default_query = ""
        else:
            return None

        text = re.sub(
            r"^(?:please\s+)?(?:can\s+(?:you|i)\s+|could\s+you\s+|would\s+you\s+)?"
            r"(?:find|search\s+for|show|see|get|send|give|i\s+want|i\s+need|i(?:'m|\s+am)\s+looking\s+for)\s+",
            "",
            text,
        )
        text = re.sub(r"^(?:me\s+)?(?:some\s+|a\s+|an\s+|the\s+)?", "", text)
        text = re.sub(r"^(?:of|for)\s+(?:me\s+)?(?:a\s+|an\s+|the\s+)?", "", text)
        query = " ".join(text.split()).strip(" ,.!?") or default_query
        return kind, query

    @staticmethod
    def _is_rpg_map_request(text):
        words = set(re.findall(r"[a-z0-9]+", text.lower()))
        return bool(words.intersection({
            "map", "battlemap", "battlemaps", "rpg", "dungeon", "cave", "cavern",
            "crypt", "ruin", "floorplan", "floorplans", "encounter", "tactical", "vtt",
            "deckplan", "deckplans",
        }))

    def _context(self, target):
        user_id = self._user_id(target)
        names = self.bot.db.get_user_characters(user_id)
        guild = getattr(target, "guild", None)
        roster = self.bot.db.list_server_characters(guild.id) if guild else []
        own_roster = [item["name"] for item in roster if str(item["user_id"]) == str(user_id)]
        return {"saved_characters": names[:25], "server_characters": own_roster[:25]}

    def _fallback(self, question, context):
        text = question.lower()
        names = context["saved_characters"]
        if any(word in text for word in ("where", "find", "lost")) and "character" in text:
            if names:
                return "I found your saved characters: " + ", ".join(f"**{name}**" for name in names) + ". Use `/bind` to choose one for this channel."
            return "I could not find a saved character for your account. Use `/importsheet` or `/importtext` to import one."
        if "import" in text or "sheet" in text:
            return "For an import problem, make sure the Google Sheet is shared as **Anyone with the link – Viewer**, then try `/importsheet`. If two sheets have the same name, provide the optional `name` field so they remain separate."
        search_url = f"https://www.google.com/search?q={quote_plus(question)}"
        return (
            "I could not produce a reliable direct answer just now. "
            f"You can [search Google for this]({search_url}), or ask me again with a little more detail."
        )

    def _verified_answer(self, question, context):
        """Answer database-backed questions without letting the model invent facts."""
        text = question.lower()
        if "character" in text and any(
            phrase in text
            for phrase in ("how many", "count", "where", "find", "lost", "list", "my character", "registered")
        ):
            names = context["saved_characters"]
            registered = context["server_characters"]
            if not names:
                return "You have exactly **0 saved characters**. Use `/importsheet` or `/importtext` to import one."

            name_list = ", ".join(f"**{name}**" for name in names)
            answer = f"You have exactly **{len(names)} saved character{'s' if len(names) != 1 else ''}**: {name_list}."
            if registered:
                registered_list = ", ".join(f"**{name}**" for name in registered)
                answer += (
                    f" In this server, exactly **{len(registered)}** of them "
                    f"{'are' if len(registered) != 1 else 'is'} registered: {registered_list}."
                )
            else:
                answer += " None of them are registered in this server yet. Import or bind one here to register it."
            if "Unknown Operator" in names:
                answer += " **Unknown Operator** is a saved placeholder name from an import; it is not thousands of extra characters."
            return answer

        if "import" in text or "sheet" in text:
            return self._fallback(question, context)
        return None

    async def _ask(self, target, question):
        is_interaction = isinstance(target, discord.Interaction)
        if is_interaction and not target.response.is_done():
            await target.response.defer(ephemeral=True)
        if not self._is_enabled(target):
            response = "The local assistant is off for your account. Use `/features action:Turn on feature:Local AI assistant scope:Just me` to enable it."
            if is_interaction:
                await target.followup.send(response, ephemeral=True)
            else:
                await target.channel.send(response, allowed_mentions=discord.AllowedMentions.none())
            return
        question = str(question or "").strip()
        if not question:
            response = "Tell me what went wrong. For example: `I can't import my sheet` or `where are my characters?`"
            if is_interaction:
                await target.followup.send(response, ephemeral=True)
            else:
                await target.send(response)
            return

        shown = discord.utils.escape_markdown(question[:1200]).replace("\n", "\n> ")
        await self._reply(target, "**You asked:**\n> " + shown + ("…" if len(question) > 1200 else ""))
        current_message = self.bot.db.get_setting(f"user:{self._user_id(target)}", "roll_message", "")
        removal = re.fullmatch(
            r"(?:please\s+)?(?:remove|delete|clear|turn off|stop)(?:\s+the|\s+my)?\s+"
            r"(?:(?:extra|custom|added)\s+)?(?:roll messages?|messages? (?:from|on|after) (?:my |the |dice )*rolls)"
            r"(?:\s+(?:for me|please))?[.!]?", question, re.I)
        exact_removal = bool(current_message) and re.fullmatch(
            r'(?:please\s+)?(?:remove|delete|clear)\s+[\"\']?' + re.escape(current_message) + r'[\"\']?(?:\s+please)?[.!]?',
            question, re.I)
        if removal or exact_removal:
            writes, originals, descriptions, errors = prepare(
                self.bot.db, self.bot.dice_service, self._user_id(target), [{"tool": "message", "value": ""}])
            await self._reply(target, "Remove your custom text from future rolls. Your other settings stay the same. Press Apply my changes.",
                view=ConfirmSettings(self.bot.db, self._user_id(target), writes, originals))
            return
        question, image_request = self._separate_image_request(question)
        if image_request:
            _, query = self._asset_request(image_request)
            assets = self.bot.get_cog("AssetLibraryCog")
            if assets:
                try:
                    await assets._search_google_image_and_send(target, query)
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                    await self._reply(target, "Image lookup failed this time. "
                                      f"[Search Google Images](https://www.google.com/search?tbm=isch&q={quote_plus(query)})")
            else:
                await self._reply(target, "Image previews are unavailable right now. "
                                  f"[Search Google Images](https://www.google.com/search?tbm=isch&q={quote_plus(query)})")
            if not question:
                return
        rules_reply = await self.rules_assistant.handle(target, question)
        if rules_reply is not None:
            answer, view = rules_reply
            await self._reply(target, answer, view=view)
            return
        question = re.sub(r"\s+", " ", question)
        asset_request = self._asset_request(question)
        # Mixed setting/image requests go through the planner so no part is silently lost.
        if asset_request and not re.search(r"\b(?:roll|rolls|settings|flavor|save|change)\b", question, re.I):
            asset_library = self.bot.get_cog("AssetLibraryCog")
            if asset_library:
                kind, query = asset_request
                if kind == "google_image":
                    await asset_library._search_google_image_and_send(target, query)
                    return
                if kind == "map":
                    await asset_library._search_google_map_and_send(target, query)
                    return
                await asset_library._search_and_send(target, kind, query, actor=getattr(target, "user", None) or getattr(target, "author", None))
                return
            await self._reply(target, "Image search is unavailable right now. "
                              f"[Open Google Images](https://www.google.com/search?tbm=isch&q={quote_plus(asset_request[1])})")
            return

        context = self._context(target)
        verified_answer = self._verified_answer(question, context)
        if verified_answer:
            if is_interaction:
                await target.followup.send(verified_answer, ephemeral=True)
            else:
                await target.channel.send(verified_answer, allowed_mentions=discord.AllowedMentions.none())
            return

        prompt = (
            f"User question: {question[:1200]}\n"
            f"User saved characters: {context['saved_characters']}\n"
            f"User characters registered in this server: {context['server_characters']}\n"
        )

        answer = None
        try:
            timeout = aiohttp.ClientTimeout(total=45)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                request = self._generation_payload(prompt)
                request["system"] = INSTRUCTIONS
                request["format"] = "json"
                request["options"]["temperature"] = 0
                request["options"]["num_predict"] = 900
                async with session.post(self.url, json=request) as resp:
                    if resp.status == 200:
                        payload = await resp.json()
                        answer = str(payload.get("response") or "").strip()
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            answer = None

        view = None
        try:
            plan = json.loads(answer or "")
            if not isinstance(plan, dict) or not isinstance(plan.get("answer"), str) or not isinstance(plan.get("unsupported"), list):
                raise ValueError("Invalid plan")
            if any(not isinstance(item, str) for item in plan["unsupported"]):
                raise ValueError("Invalid limitations")
            writes, originals, descriptions, errors = prepare(
                self.bot.db, self.bot.dice_service, self._user_id(target), plan.get("actions"))
            lines = descriptions + ["Cannot do: " + item for item in plan["unsupported"] + errors]
            if asset_request:
                lines.append("For the image portion: "
                             f"[Google Images search](https://www.google.com/search?tbm=isch&q={quote_plus(asset_request[1])})")
            if writes:
                view = ConfirmSettings(self.bot.db, self._user_id(target), writes, originals)
                lines.insert(0, "Proposed changes to YOUR rolls (/d, /roll, !roll, saved rolls, Roll Again). Nothing saved yet:")
                lines.append("Review the changes, then press Apply my changes. Specialized attack/skill commands are unchanged.")
            elif not descriptions and not errors:
                lines.insert(0, plan["answer"] or "Please describe the change you want.")
            answer = "\n".join(lines)
            if len(answer) > 1900:
                view = None
                answer = "That request is too large to preview safely. Nothing changed; please ask for fewer changes at once."
        except (ValueError, TypeError, KeyError):
            answer = "I couldn't reliably interpret that request. Nothing changed. Please try a shorter request."
        await self._reply(target, answer, view=view)

    async def _reply(self, target, answer, **kwargs):
        is_interaction = isinstance(target, discord.Interaction)
        if kwargs.get("view") is None:
            kwargs.pop("view", None)
        kwargs["allowed_mentions"] = discord.AllowedMentions.none()
        if is_interaction:
            await target.followup.send(answer, ephemeral=True, **kwargs)
        else:
            await target.channel.send(answer, **kwargs)

    @app_commands.command(name="ask", description="Ask the local DICE support helper for help.")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def ask_slash(self, interaction: discord.Interaction, question: str):
        await self._ask(interaction, question)

    @commands.command(name="ask", help="Ask the local support helper.")
    async def ask_prefix(self, ctx, *, question: str):
        await self._ask(ctx, question)

    async def handle_message(self, message):
        if not self._is_enabled(message):
            return False
        mentioned = bool(self.bot.user and self.bot.user in message.mentions)
        text = str(message.content or "").strip()
        starts_with_ask = text.lower() == "ask" or text.lower().startswith("ask ")
        if not mentioned and not starts_with_ask:
            return False
        question = re.sub(rf"<@!?{self.bot.user.id}>", "", text).strip() if mentioned else text[3:].strip(" ,:")
        await self._ask(message, question)
        return True


async def setup(bot):
    await bot.add_cog(AssistantCog(bot))

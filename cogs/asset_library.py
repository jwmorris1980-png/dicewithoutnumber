import discord
from discord import app_commands
from discord.ext import commands
import json
from pathlib import Path
import random
import os
import re
import time
import urllib.parse
import io
import asyncio
import aiohttp
from services.image_attachment import download_image

from services.image_catalog_service import ImageCatalogService, _load_admin_key
from services.focused_rpg_map_search import focused_map_search, requested_map_terms
from services.verified_map_library import find_verified_map


class MapEditorLaunchButton(discord.ui.Button):
    def __init__(self, cog, image_url=None):
        super().__init__(
            label="Edit Map / Add Tokens",
            style=discord.ButtonStyle.primary,
            custom_id="launch-map-editor",
        )
        self.cog = cog
        self.image_url = image_url

    async def callback(self, interaction: discord.Interaction):
        image_url = self.image_url
        if not image_url and interaction.message and interaction.message.embeds:
            image_url = interaction.message.embeds[0].image.url
        web_service = getattr(self.cog.bot, "web_service", None)
        if not web_service or not image_url or not interaction.guild_id or not interaction.channel_id:
            await interaction.response.send_message(
                "The embedded map editor is unavailable in this channel.", ephemeral=True
            )
            return
        web_service.queue_map_editor(
            interaction.guild_id, interaction.channel_id, image_url
        )
        try:
            await interaction.response.launch_activity()
        except discord.HTTPException:
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "Discord could not open the embedded map editor.", ephemeral=True
                )


class OriginalMapCopyButton(discord.ui.Button):
    def __init__(self, image_url=None):
        super().__init__(
            label="Copy Image",
            style=discord.ButtonStyle.secondary,
            custom_id="copy-map-image",
        )
        self.image_url = image_url

    async def callback(self, interaction: discord.Interaction):
        image_url = self.image_url
        if not image_url and interaction.message and interaction.message.embeds:
            image_url = interaction.message.embeds[0].image.url
        if not image_url:
            await interaction.response.send_message("The map image is unavailable.", ephemeral=True)
            return
        embed = discord.Embed(
            title="Copyable Map Image",
            description="Open the image, then use **Copy Image** or **Save Image**.",
            color=discord.Color.blurple(),
        )
        embed.set_image(url=image_url)
        await interaction.response.send_message(embed=embed, ephemeral=True)


class PersistentMapResultView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.add_item(MapEditorLaunchButton(cog))
        self.add_item(OriginalMapCopyButton())


class LegacyMapEditorButton(discord.ui.DynamicItem[discord.ui.Button], template=r"launch-map-editor:\d+"):
    def __init__(self, custom_id="launch-map-editor:0"):
        super().__init__(discord.ui.Button(label="Edit Map / Add Tokens", style=discord.ButtonStyle.primary, custom_id=custom_id))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item.custom_id)

    async def callback(self, interaction: discord.Interaction):
        cog = interaction.client.get_cog("AssetLibraryCog")
        image_url = interaction.message.embeds[0].image.url if interaction.message and interaction.message.embeds else None
        web_service = getattr(interaction.client, "web_service", None)
        if not cog or not web_service or not image_url or not interaction.guild_id or not interaction.channel_id:
            await interaction.response.send_message("The embedded map editor is unavailable in this channel.", ephemeral=True)
            return
        web_service.queue_map_editor(interaction.guild_id, interaction.channel_id, image_url)
        await interaction.response.launch_activity()


class LegacyMapCopyButton(discord.ui.DynamicItem[discord.ui.Button], template=r"copy-map-image:\d+"):
    def __init__(self, custom_id="copy-map-image:0"):
        super().__init__(discord.ui.Button(label="Copy Image", style=discord.ButtonStyle.secondary, custom_id=custom_id))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item.custom_id)

    async def callback(self, interaction: discord.Interaction):
        image_url = interaction.message.embeds[0].image.url if interaction.message and interaction.message.embeds else None
        if not image_url:
            await interaction.response.send_message("The map image is unavailable.", ephemeral=True)
            return
        embed = discord.Embed(title="Copyable Map Image", description="Open the image, then use **Copy Image** or **Save Image**.", color=discord.Color.blurple())
        embed.set_image(url=image_url)
        await interaction.response.send_message(embed=embed, ephemeral=True)


class SharedMapEditorLaunchButton(discord.ui.Button):
    def __init__(self, cog):
        super().__init__(
            label="Open Shared Map",
            style=discord.ButtonStyle.success,
            custom_id="open-shared-map-editor",
        )
        self.cog = cog

    async def callback(self, interaction: discord.Interaction):
        if not interaction.guild_id or not interaction.channel_id:
            await interaction.response.send_message("Shared maps open inside a server channel.", ephemeral=True)
            return
        tracker = self.cog.bot.db.get_tracker(interaction.guild_id, interaction.channel_id) or {}
        session = tracker.get("quick_map_editor") or {}
        if session.get("expires", 0) <= time.time():
            await interaction.response.send_message("This shared map has expired.", ephemeral=True)
            return
        web_service = getattr(self.cog.bot, "web_service", None)
        if web_service:
            web_service._pending_map_editors[(str(interaction.guild_id), str(interaction.channel_id))] = session
        try:
            await interaction.response.launch_activity()
        except discord.HTTPException:
            if not interaction.response.is_done():
                await interaction.response.send_message("Discord could not open the shared map.", ephemeral=True)


class SharedMapCopyButton(discord.ui.Button):
    def __init__(self, cog):
        super().__init__(
            label="Get Copyable Image",
            style=discord.ButtonStyle.secondary,
            custom_id="copy-shared-map-image",
        )
        self.cog = cog

    async def callback(self, interaction: discord.Interaction):
        web_service = getattr(self.cog.bot, "web_service", None)
        if not web_service or not interaction.guild_id or not interaction.channel_id:
            await interaction.response.send_message("The map image is unavailable here.", ephemeral=True)
            return
        path = web_service.map_editor_snapshot_path(interaction.guild_id, interaction.channel_id)
        if not os.path.isfile(path):
            await interaction.response.send_message(
                "No edited image has been saved yet. Open the map and choose **Save Copy for Discord** first.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            "Open this image to copy or save it:",
            file=discord.File(path, filename="edited-rpg-map.png"),
            ephemeral=True,
        )


class SharedMapEditorView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.add_item(SharedMapEditorLaunchButton(cog))
        self.add_item(SharedMapCopyButton(cog))


class MapFeedbackModal(discord.ui.Modal, title="What should the map do better?"):
    correction = discord.ui.TextInput(
        label="Describe the problem or desired map",
        style=discord.TextStyle.paragraph,
        placeholder="Example: realistic forest battlemap with paths, cover, and a campsite",
        min_length=3,
        max_length=500,
    )

    def __init__(self, view):
        super().__init__()
        self.feedback_view = view

    async def on_submit(self, interaction: discord.Interaction):
        note = str(self.correction.value).strip()
        view = self.feedback_view
        view.cog._record_map_feedback(view.actor_id, view.query, view.candidate_key, "bad", note)
        await interaction.response.defer()
        await view.cog._search_and_send(
            interaction,
            "map",
            f"{view.query} {note}",
            actor=interaction.user,
            exclude_candidates={view.candidate_key},
        )


class MapFeedbackView(discord.ui.View):
    def __init__(self, cog, *, query, actor_id, candidate_key, source, entry=None):
        super().__init__(timeout=900)
        self.cog = cog
        self.query = query
        self.actor_id = int(actor_id) if actor_id is not None else None
        self.candidate_key = candidate_key
        self.source = source
        if entry and str(entry.get("source_page") or "").startswith(("http://", "https://")):
            self.add_item(discord.ui.Button(label="Source", url=entry["source_page"]))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.actor_id is not None and interaction.user.id != self.actor_id:
            await interaction.response.send_message("Only the person who requested this map can teach this result.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Good map", emoji="👍", style=discord.ButtonStyle.success)
    async def good(self, interaction: discord.Interaction, _button: discord.ui.Button):
        self.cog._record_map_feedback(self.actor_id, self.query, self.candidate_key, "good", "")
        await interaction.response.send_message("Saved. I’ll favor this kind of result for similar requests.", ephemeral=True)

    @discord.ui.button(label="Try another", emoji="🔄", style=discord.ButtonStyle.primary)
    async def retry(self, interaction: discord.Interaction, _button: discord.ui.Button):
        self.cog._record_map_feedback(self.actor_id, self.query, self.candidate_key, "bad", "try another")
        await interaction.response.defer()
        await self.cog._search_and_send(
            interaction,
            "map",
            self.query,
            actor=interaction.user,
            exclude_candidates={self.candidate_key},
        )

    @discord.ui.button(label="Explain problem", emoji="✍️", style=discord.ButtonStyle.secondary)
    async def explain(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await interaction.response.send_modal(MapFeedbackModal(self))

    @discord.ui.button(label="Why this map?", emoji="🔍", style=discord.ButtonStyle.secondary)
    async def debug(self, interaction: discord.Interaction, _button: discord.ui.Button):
        learned = self.cog._learned_notes(self.actor_id, self.query)
        details = f"Query: `{self.query}`\nRoute: `{self.source}`\nCandidate: `{self.candidate_key}`"
        if learned:
            details += f"\nRemembered correction: `{learned[-1][:300]}`"
        await interaction.response.send_message(details, ephemeral=True)


class AssetLibraryCog(commands.Cog):
    LOCAL_LIBRARY = Path(__file__).resolve().parents[1] / "data" / "library"
    LOCAL_MAPS = {
        "cave": ("map_cave.png", {"cave", "cavern", "underground", "tunnel"}),
        "city": ("map_city.png", {"city", "urban", "street", "town"}),
        "desert": ("map_desert.png", {"desert", "wasteland", "arid"}),
        "dungeon": ("map_dungeon.png", {"dungeon", "ruin", "crypt", "temple"}),
        "forest": ("map_forest.png", {"forest", "woods", "wilderness"}),
        "space": ("map_space.png", {"space", "station", "ship", "starship", "sector"}),
    }
    WATCH_FILE = Path(
        os.getenv(
            "MAP_SEARCH_WATCH_FILE",
            ".cache/map_search_watch.jsonl" if os.name == "nt" else "/var/lib/dicewithoutnumber/map_search_watch.jsonl",
        )
    )
    FEEDBACK_FILE = Path(
        os.getenv(
            "MAP_FEEDBACK_FILE",
            "data/map_feedback.json" if os.name == "nt" else "/var/lib/dicewithoutnumber/map_feedback.json",
        )
    )

    def __init__(self, bot):
        self.bot = bot
        self.catalog = ImageCatalogService()

    async def cog_load(self):
        self.bot.add_view(SharedMapEditorView(self))
        self.bot.add_view(PersistentMapResultView(self))
        self.bot.add_dynamic_items(LegacyMapEditorButton, LegacyMapCopyButton)

    @staticmethod
    def _feedback_query_key(query):
        terms = requested_map_terms(query)
        return " ".join(sorted(set(terms))) or "general"

    def _load_map_feedback(self):
        try:
            data = json.loads(self.FEEDBACK_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {"users": {}}
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {"users": {}}

    def _record_map_feedback(self, user_id, query, candidate_key, rating, note):
        if user_id is None:
            return
        data = self._load_map_feedback()
        users = data.setdefault("users", {})
        bucket = users.setdefault(str(user_id), {}).setdefault(
            self._feedback_query_key(query), {"avoid": [], "liked": [], "notes": []}
        )
        target = "liked" if rating == "good" else "avoid"
        if candidate_key and candidate_key not in bucket[target]:
            bucket[target].append(candidate_key)
        if note and note != "try another" and note not in bucket["notes"]:
            bucket["notes"].append(note[:500])
        bucket["avoid"] = bucket["avoid"][-50:]
        bucket["liked"] = bucket["liked"][-20:]
        bucket["notes"] = bucket["notes"][-10:]
        try:
            self.FEEDBACK_FILE.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.FEEDBACK_FILE.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            temporary.replace(self.FEEDBACK_FILE)
        except OSError:
            pass

    def _feedback_bucket(self, user_id, query):
        if user_id is None:
            return {}
        return self._load_map_feedback().get("users", {}).get(str(user_id), {}).get(self._feedback_query_key(query), {})

    def _learned_notes(self, user_id, query):
        return list(self._feedback_bucket(user_id, query).get("notes", []))

    @staticmethod
    def _candidate_key(entry, source):
        return str(entry.get("id") or entry.get("url") or entry.get("source_page") or f"{source}:{entry.get('name', 'unknown')}")

    @staticmethod
    def _is_test_area(target) -> bool:
        """New feature behavior is limited to the designated Discord test server."""
        test_guild_id = os.getenv("TEST_GUILD_ID", "").strip()
        guild = getattr(target, "guild", None)
        if guild is None:
            guild = getattr(target, "guild_id", None)
        guild_id = getattr(guild, "id", guild)
        return bool(test_guild_id and str(guild_id) == test_guild_id)

    async def cog_unload(self):
        await self.catalog.close()

    # ------------------------------------------------------------------
    # Core send helper
    # ------------------------------------------------------------------

    @classmethod
    def _find_local_map(cls, query: str):
        words = set(str(query or "").lower().replace("-", " ").split())
        for name, (filename, tags) in cls.LOCAL_MAPS.items():
            if name in words or words.intersection(tags):
                path = cls.LOCAL_LIBRARY / filename
                if path.is_file():
                    return name, path
        if not words:
            name = random.choice(sorted(cls.LOCAL_MAPS))
            path = cls.LOCAL_LIBRARY / cls.LOCAL_MAPS[name][0]
            if path.is_file():
                return name, path
        return None

    async def _send_local_map(self, target, name: str, path: Path, *, view=None):
        filename = path.name
        # Upload the image like a user pasted it into chat. Discord renders a
        # standalone image upload directly in the message at full inline size.
        await _reply(
            target,
            f"**{name.title()} Map**",
            file=discord.File(path, filename=filename),
            view=view,
        )

    async def _send_catalog_result(self, target, entry: dict, *, view=None):
        """Build and send a Discord embed for a catalog entry."""
        data = ImageCatalogService.build_embed_data(entry)

        embed = discord.Embed(
            title=data["title"],
            description=data["description"],
            color=discord.Color.teal(),
            url=data["url"] or None,
        )
        for field in data["fields"]:
            embed.add_field(name=field["name"], value=field["value"], inline=field["inline"])
        embed.set_footer(text=data["footer"])

        # If the entry has a direct image URL, show it inline
        if data.get("image_url"):
            embed.set_image(url=data["image_url"])

        # Source button
        view = view or discord.ui.View(timeout=None)
        web_service = getattr(self.bot, "web_service", None)
        if (
            entry.get("type") == "map"
            and data.get("image_url")
            and web_service
            and len(view.children) < 5
        ):
            view.add_item(MapEditorLaunchButton(self, data["image_url"]))
            if len(view.children) < 5:
                view.add_item(OriginalMapCopyButton(data["image_url"]))
        if (
            entry.get("source_page")
            and not isinstance(view, MapFeedbackView)
            and len(view.children) < 5
        ):
            view.add_item(discord.ui.Button(
                label="View Source / Download",
                url=entry["source_page"],
                style=discord.ButtonStyle.link,
            ))
        if entry.get("license_url") and len(view.children) < 5:
            view.add_item(discord.ui.Button(
                label=entry.get("license", "License"),
                url=entry["license_url"],
                style=discord.ButtonStyle.link,
            ))

        await _reply(target, embed=embed, view=view)

    def _map_feedback_view(self, actor, query, entry, source):
        actor_id = getattr(actor, "id", None)
        return MapFeedbackView(
            self,
            query=query,
            actor_id=actor_id,
            candidate_key=self._candidate_key(entry, source),
            source=source,
            entry=entry,
        )

    async def _search_and_send(self, target, kind: str, query: str, actor=None, exclude_candidates=None):
        """Query the catalog and send the best match, or a clear 'not found' message."""
        await _defer(target)
        actor = actor or getattr(target, "user", None) or getattr(target, "author", None)
        actor_id = getattr(actor, "id", None)
        feedback = self._feedback_bucket(actor_id, query)
        excluded = set(exclude_candidates or ()) | set(feedback.get("avoid", []))
        notes = self._learned_notes(actor_id, query)
        effective_query = " ".join([query, notes[-1] if notes else ""]).strip()

        if kind == "map":
            normalized_query = " ".join(str(query or "").lower().split())
            if normalized_query.startswith(("built in ", "builtin ", "generated ")):
                local_query = normalized_query.split(" ", 1)[1]
                local_map = self._find_local_map(local_query)
                if local_map:
                    entry = {"id": f"builtin:{local_map[0]}", "name": local_map[0], "source_page": "Built-in library"}
                    view = self._map_feedback_view(actor, query, entry, "explicit built-in")
                    await self._send_local_map(target, *local_map, view=view)
                    await self._audit_map_search(target, actor, query, "explicit built-in", entry)
                    return
            focused_maps = focused_map_search(effective_query, limit=10)
            candidates = [entry for entry in focused_maps if self._candidate_key(entry, "focused index") not in excluded]
            liked = set(feedback.get("liked", []))
            candidates.sort(key=lambda entry: self._candidate_key(entry, "focused index") not in liked)
            if candidates:
                chosen = candidates[0]
                await self._send_catalog_result(
                    target, chosen, view=self._map_feedback_view(actor, query, chosen, "verified map index")
                )
                await self._audit_map_search(target, actor, query, "verified map index", chosen)
                return
            verified_map = find_verified_map(effective_query)
            if verified_map and self._candidate_key(verified_map, "approved library") not in excluded:
                await self._send_catalog_result(
                    target, verified_map, view=self._map_feedback_view(actor, query, verified_map, "approved library")
                )
                await self._audit_map_search(target, actor, query, "approved library", verified_map)
                return
            openverse_map = await self.catalog.search_openverse_map(effective_query)
            if openverse_map and self._candidate_key(openverse_map, "Openverse fallback") not in excluded:
                await self._send_catalog_result(
                    target, openverse_map, view=self._map_feedback_view(actor, query, openverse_map, "Openverse fallback")
                )
                await self._audit_map_search(target, actor, query, "Openverse fallback", openverse_map)
                return
            google_candidate = await self.catalog.search_google_map_candidate(effective_query)
            if google_candidate and self._candidate_key(google_candidate, "Google candidate") not in excluded:
                await self._send_catalog_result(
                    target, google_candidate, view=self._map_feedback_view(actor, query, google_candidate, "Google candidate")
                )
                await self._audit_map_search(target, actor, query, "Google candidate", google_candidate)
                return
            local_map = self._find_local_map(effective_query)
            if local_map:
                entry = {"id": f"builtin:{local_map[0]}", "name": local_map[0], "source_page": "Built-in library"}
                if entry["id"] not in excluded:
                    await self._send_local_map(
                        target, *local_map, view=self._map_feedback_view(actor, query, entry, "built-in fallback")
                    )
                    await self._audit_map_search(target, actor, query, "built-in fallback", entry)
                    return
            await _reply(
                target,
                f"I could not find a displayable open-license RPG map for **{query or 'that request'}**. "
                "Try a simpler phrase like `forest`, `dungeon`, `city`, or `space station`.",
            )
            await self._audit_map_search(target, actor, query, "no match", None)
            return

        # Parse query words into tags + free-text
        tags = query.replace(",", " ").strip() if query else None

        entry = await self.catalog.random_image(image_type=kind, tags=tags or None)

        if entry is None:
            # Try broader search without tag filter
            if tags:
                entry = await self.catalog.random_image(image_type=kind)

        if entry is None:
            msg = (
                f"No {kind} found"
                + (f" matching **{query}**" if query else "")
                + ".\n"
                "The image catalog has no match for that search. "
                "Images are never generated — only real free sources are used."
            )
            await _reply(target, msg)
            return

        if kind == "map" and self._is_test_area(target) and not ImageCatalogService.displayable_image_url(entry):
            choices = ", ".join(sorted(self.LOCAL_MAPS))
            await _reply(
                target,
                f"I found a credited source for **{entry.get('name', query or 'that map')}**, but it "
                "does not provide an image Discord can display directly.\n"
                f"Ask for one of the visible built-in maps: **{choices}**.\n"
                f"Source: {entry.get('source_page') or entry.get('url')}",
            )
            return

        await self._send_catalog_result(target, entry)

    async def _search_google_image_and_send(self, target, query: str):
        """Show a Google image result with a link to its originating page."""
        await _defer(target)
        result = await self.catalog.search_google_image(query)
        if not result:
            await _reply(
                target,
                "I couldn't retrieve an image preview right now. "
                f"[Search Google Images](https://www.google.com/search?tbm=isch&q={urllib.parse.quote_plus(query)})",
            )
            return

        embed = discord.Embed(title=result["name"][:256], color=discord.Color.teal())
        try:
            data, extension = await download_image(result["image_url"])
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            await _reply(target, "I found a picture, but its host wouldn't let me attach it here. "
                         "Please try another image search. I haven't uploaded a copy.")
            return
        attachment = discord.File(io.BytesIO(data), filename=f"dice-image.{extension}")
        embed.set_image(url=f"attachment://{attachment.filename}")
        if result["source_page"]:
            embed.add_field(name="Source", value=result["source_page"][:1024], inline=False)
        embed.set_footer(text=f"{result.get('provider', 'Image')} result — open the source page for licensing and attribution.")
        await _reply(target, content="Picture attached — open it in Discord to copy or save it.", embed=embed, file=attachment)

    async def _search_google_map_and_send(self, target, query: str):
        """Return a relevant Google image-search result; never substitute a local map."""
        await _defer(target)
        result = await self.catalog.search_google_map_candidate(query)
        if not result:
            await _reply(
                target,
                "Google map search is unavailable right now. The owner must configure "
                "`SERPAPI_API_KEY` before I can return a Google Images result.",
            )
            return
        await self._send_catalog_result(target, result)

    # ------------------------------------------------------------------
    # Slash commands
    # ------------------------------------------------------------------

    @app_commands.command(name="maplibrary", description="Find a free map from the SWN/CWN/WWN image catalog.")
    @app_commands.describe(query="Keywords to search for, e.g. 'space station' or 'ruins'")
    async def maplibrary_slash(self, interaction: discord.Interaction, query: str = ""):
        await self._search_and_send(interaction, "map", query, actor=interaction.user)

    @app_commands.command(name="portraitlibrary", description="Find a free portrait from the SWN/CWN/WWN image catalog.")
    @app_commands.describe(query="Keywords to search for, e.g. 'psychic female' or 'corporate npc'")
    async def portraitlibrary_slash(self, interaction: discord.Interaction, query: str = ""):
        await self._search_and_send(interaction, "portrait", query, actor=interaction.user)

    @app_commands.command(name="randomimage", description="Get a random free map or portrait from the catalog.")
    @app_commands.describe(
        image_type="map or portrait (leave blank for either)",
        system="SWN, CWN, or WWN (leave blank for all)",
    )
    async def randomimage_slash(
        self,
        interaction: discord.Interaction,
        image_type: str = "",
        system: str = "",
    ):
        await _defer(interaction)
        entry = await self.catalog.random_image(
            image_type=image_type or None,
            system=system.upper() or None,
        )
        if entry is None:
            await _reply(interaction, "No images found in the catalog for those filters.")
            return
        await self._send_catalog_result(interaction, entry)

    # ------------------------------------------------------------------
    # Admin: add image
    # ------------------------------------------------------------------

    @app_commands.command(name="addimage", description="[Admin] Add a free image to the catalog.")
    @app_commands.describe(
        image_id="Unique ID, e.g. swn-map-042",
        image_type="map or portrait",
        name="Display name",
        url="Direct image URL (must be a free/licensed image)",
        source_page="Page where the image lives / can be downloaded",
        artist="Artist or creator name",
        license="License name, e.g. CC BY 4.0 or CC0",
        license_url="URL to the license text",
        attribution="Full attribution string to display to users",
        tags="Comma-separated tags, e.g. space,station,interior",
        systems="Comma-separated systems, e.g. SWN,CWN",
        description="Short description of the image",
    )
    async def addimage_slash(
        self,
        interaction: discord.Interaction,
        image_id: str,
        image_type: str,
        name: str,
        url: str,
        source_page: str,
        artist: str,
        license: str,
        license_url: str,
        attribution: str,
        tags: str = "",
        systems: str = "SWN,CWN",
        description: str = "",
    ):
        permissions = getattr(interaction.user, "guild_permissions", None)
        authorized = await self.bot.is_owner(interaction.user)
        if permissions:
            authorized = authorized or permissions.administrator or permissions.manage_guild
        if not authorized:
            await interaction.response.send_message(
                "Only the bot owner or a server administrator can add catalog images.",
                ephemeral=True,
            )
            return

        admin_key = _load_admin_key()
        if not admin_key:
            await interaction.response.send_message(
                "Image admin key is not configured on this server. Cannot add images.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        entry = {
            "id": image_id.strip(),
            "type": image_type.lower().strip(),
            "name": name.strip(),
            "description": description.strip(),
            "url": url.strip(),
            "thumbnail_url": "",
            "source_page": source_page.strip(),
            "artist": artist.strip(),
            "license": license.strip(),
            "license_url": license_url.strip(),
            "attribution": attribution.strip(),
            "tags": [t.strip() for t in tags.split(",") if t.strip()],
            "system": [s.strip().upper() for s in systems.split(",") if s.strip()],
            "added": "",
        }

        try:
            result = await self.catalog.add_image(entry, admin_key)
            await interaction.followup.send(
                f"Added **{name}** (`{image_id}`) to the catalog.", ephemeral=True
            )
        except Exception as exc:
            await interaction.followup.send(
                f"Failed to add image: {exc}", ephemeral=True
            )

    # ------------------------------------------------------------------
    # Prefix commands
    # ------------------------------------------------------------------

    @commands.command(name="maplibrary", aliases=["findmap"])
    async def maplibrary_prefix(self, ctx, *, query: str = ""):
        await self._search_and_send(ctx, "map", query, actor=ctx.author)

    @commands.command(name="portraitlibrary", aliases=["findportrait"])
    async def portraitlibrary_prefix(self, ctx, *, query: str = ""):
        await self._search_and_send(ctx, "portrait", query, actor=ctx.author)

    # ------------------------------------------------------------------
    # Natural-language message handler (called from bot.py if wired up)
    # ------------------------------------------------------------------

    async def handle_message(self, message):
        text = " ".join(str(message.content or "").strip().split())
        lower = text.lower()
        while lower.startswith(("and ", "ok ", "okay ", "um ", "uh ")):
            text = text.split(" ", 1)[1] if " " in text else ""
            lower = text.lower()

        visual_request = _plain_visual_request(text)
        if visual_request:
            kind, query = visual_request
            if kind == "map":
                await self._search_google_map_and_send(message.channel, query)
            else:
                await self._search_google_image_and_send(message.channel, query)
            return True

        for prefix, kind in (
            ("find map ", "map"),
            ("search map ", "map"),
            ("show map ", "map"),
            ("map ", "map"),
            ("give me a map ", "map"),
            ("find portrait ", "portrait"),
            ("show portrait ", "portrait"),
        ):
            if lower.startswith(prefix):
                query = text[len(prefix):]
                if kind == "map":
                    await self._search_google_map_and_send(message.channel, query)
                else:
                    await self._search_and_send(
                        message.channel, kind, query, actor=getattr(message, "author", None)
                    )
                return True
        return False

    async def _audit_map_search(self, target, actor, query: str, source: str, entry: dict | None):
        """Quiet local watch log for improving map search quality without DMs."""
        if os.getenv("MAP_SEARCH_WATCH", "1").strip().lower() in {"0", "false", "off", "no"}:
            return
        guild = getattr(target, "guild", None)
        if guild is None:
            guild = getattr(target, "guild_id", None)
        guild_id = getattr(guild, "id", guild)
        if not self._is_test_area(target):
            return
        name = entry.get("name", "No map selected") if entry else "No map selected"
        link = (entry or {}).get("source_page") or (entry or {}).get("url") or "No source"
        user = str(actor or "Unknown user")
        record = {
            "checked_at": int(time.time()),
            "query": query or "",
            "source": source,
            "picked": name,
            "user": user,
            "guild_id": str(guild_id),
            "source_link": link,
            "image_url": (entry or {}).get("url") or "",
            "license": (entry or {}).get("license") or "",
        }
        try:
            self.WATCH_FILE.parent.mkdir(parents=True, exist_ok=True)
            with self.WATCH_FILE.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=True) + "\n")
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _defer(target):
    if isinstance(target, discord.Interaction) and not target.response.is_done():
        await target.response.defer()


async def _reply(target, content=None, **kwargs):
    kwargs["allowed_mentions"] = discord.AllowedMentions.none()
    if isinstance(target, discord.Interaction):
        if not target.response.is_done():
            await target.response.send_message(content, **kwargs)
        else:
            await target.followup.send(content, **kwargs)
    else:
        destination = getattr(target, "channel", None) or target
        await destination.send(content, **kwargs)


RPG_MAP_REQUEST_TERMS = {
    "battlemap", "battlemaps", "dungeon", "cave", "cavern", "crypt", "ruin",
    "floorplan", "floorplans", "encounter", "tactical", "vtt", "deckplan", "deckplans",
}


def _plain_visual_request(text: str) -> tuple[str, str] | None:
    """Extract an unprefixed request such as "show me a picture of a cat"."""
    match = re.match(
        r"^(?:please\s+)?(?:can\s+you\s+|could\s+you\s+|would\s+you\s+)?"
        r"(?:show|find|search(?:\s+for)?|get|send)\s+(?:me\s+)?"
        r"(?:some\s+|an?\s+|the\s+)?(?:image|picture|photo|artwork|illustration)s?"
        r"(?:\s+(?:of|for)\s+|\s+)(.+?)\s*[?!.,]*$",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    query = match.group(1).strip()
    words = set(re.findall(r"[a-z0-9]+", query.lower()))
    if "map" in words or "rpg" in words or words.intersection(RPG_MAP_REQUEST_TERMS):
        return "map", query
    return "image", query


def _plain_image_request(text: str) -> str | None:
    """Compatibility wrapper for callers that only need the extracted query."""
    request = _plain_visual_request(text)
    return request[1] if request else ""


async def setup(bot):
    await bot.add_cog(AssetLibraryCog(bot))

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cogs.asset_library import AssetLibraryCog, MapEditorLaunchButton, OriginalMapCopyButton, MapFeedbackView, _plain_image_request, _plain_visual_request
from services.image_catalog_service import _openverse_image_candidate, _serpapi_image_candidate


def test_plain_picture_request_needs_no_command_or_bot_mention():
    assert _plain_image_request("show me a picture of a cat") == "a cat"


def test_plain_photo_request_accepts_polite_wording():
    assert _plain_image_request("Could you send me a photo of a lunar base?") == "a lunar base"


def test_rpg_dungeon_picture_routes_to_map_search_not_generic_images():
    assert _plain_visual_request("Show me a picture of a RPG dungeon") == ("map", "a RPG dungeon")


def test_generic_cat_picture_stays_on_the_generic_image_path():
    assert _plain_visual_request("show me a picture of a cat") == ("image", "a cat")


def test_openverse_fallback_only_accepts_displayable_openly_licensed_images():
    result = _openverse_image_candidate([
        {"url": "https://example.com/no-license.jpg", "license": ""},
        {
            "title": "A cat",
            "url": "https://example.com/cat.jpg",
            "license": "by",
            "foreign_landing_url": "https://example.com/cat",
        },
    ])

    assert result == {
        "name": "A cat",
        "image_url": "https://example.com/cat.jpg",
        "source_page": "https://example.com/cat",
        "provider": "Openverse",
    }


def test_serpapi_map_candidate_uses_google_image_and_source_page():
    result = _serpapi_image_candidate([{
        "title": "RPG dungeon map", "original": "https://example.com/dungeon.jpg",
        "thumbnail": "https://example.com/dungeon-thumb.jpg", "link": "https://example.com/dungeon",
        "source": "Example Maps",
    }], map_result=True)

    assert result["url"] == "https://example.com/dungeon.jpg"
    assert result["source_page"] == "https://example.com/dungeon"


def test_serpapi_map_candidate_skips_music_and_video_thumbnails():
    result = _serpapi_image_candidate([
        {
            "title": "Magical RPG Music & Enchanting Forest Music - Map",
            "original": "https://i.ytimg.com/music.jpg",
            "link": "https://youtube.com/watch?v=bad",
            "source": "YouTube",
        },
        {
            "title": "Forest Clearing Battle Map for VTT",
            "original": "https://example.com/forest-battlemap.jpg",
            "link": "https://example.com/forest-map",
            "source": "Example Maps",
        },
    ], map_result=True, query="map rpg forest")

    assert result["name"] == "Forest Clearing Battle Map for VTT"
    assert result["url"] == "https://example.com/forest-battlemap.jpg"


def test_serpapi_map_candidate_skips_scenic_art_for_a_top_down_battlemap():
    result = _serpapi_image_candidate([
        {
            "title": "Elven Forest | Animated D&D VTT Digital Fantasy Art Background",
            "original": "https://example.com/animated-forest.gif",
            "link": "https://example.com/animated-forest",
            "source": "Fantasy Art",
        },
        {
            "title": "Top Down Forest Battlemap for VTT",
            "original": "https://example.com/top-down-forest.jpg",
            "link": "https://example.com/top-down-forest",
            "source": "Battlemap Maker",
        },
    ], map_result=True, query="map of an rpg forest")

    assert result["name"] == "Top Down Forest Battlemap for VTT"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_plain_forest_request_prefers_verified_battlemap(tmp_path, monkeypatch):
    bot = SimpleNamespace()
    cog = AssetLibraryCog(bot)
    monkeypatch.setattr(cog, "FEEDBACK_FILE", tmp_path / "feedback.json")
    target = SimpleNamespace(send=AsyncMock(), guild=None)
    actor = SimpleNamespace(id=42)

    await cog._search_and_send(target, "map", "of a forest", actor=actor)

    kwargs = target.send.await_args.kwargs
    assert "embed" in kwargs
    assert "forest" in (kwargs["embed"].description or "").lower() or "forest" in kwargs["embed"].title.lower()
    assert isinstance(kwargs["view"], MapFeedbackView)
    assert kwargs["view"].source == "verified map index"
    assert "file" not in kwargs
    await cog.catalog.close()


def test_map_feedback_remembers_correction_and_rejected_candidate(tmp_path, monkeypatch):
    cog = AssetLibraryCog(SimpleNamespace())
    monkeypatch.setattr(cog, "FEEDBACK_FILE", tmp_path / "feedback.json")

    cog._record_map_feedback(
        42,
        "of a forest",
        "bad-forest-map",
        "bad",
        "realistic battlemap with paths and useful cover",
    )

    bucket = cog._feedback_bucket(42, "forest")
    assert "bad-forest-map" in bucket["avoid"]
    assert cog._learned_notes(42, "map of a forest") == [
        "realistic battlemap with paths and useful cover"
    ]


@pytest.mark.anyio
async def test_try_another_excludes_the_previous_map(tmp_path, monkeypatch):
    first = {"id": "first", "name": "First Forest", "type": "map", "url": "https://example.com/first.jpg"}
    second = {"id": "second", "name": "Better Forest", "type": "map", "url": "https://example.com/second.jpg"}
    monkeypatch.setattr("cogs.asset_library.focused_map_search", lambda _query, limit=10: [first, second])
    cog = AssetLibraryCog(SimpleNamespace())
    monkeypatch.setattr(cog, "FEEDBACK_FILE", tmp_path / "feedback.json")
    cog._send_catalog_result = AsyncMock()
    cog._audit_map_search = AsyncMock()
    actor = SimpleNamespace(id=42)

    await cog._search_and_send(
        SimpleNamespace(guild=None),
        "map",
        "forest",
        actor=actor,
        exclude_candidates={"first"},
    )

    assert cog._send_catalog_result.await_args.args[1] is second
    await cog.catalog.close()


@pytest.mark.anyio
async def test_plain_map_prefix_uses_google_search_not_local_map():
    cog = AssetLibraryCog(SimpleNamespace())
    cog._search_google_map_and_send = AsyncMock()
    cog._search_and_send = AsyncMock()
    message = SimpleNamespace(
        content="map of rpg forest",
        channel=SimpleNamespace(),
        author=SimpleNamespace(id=42),
    )

    handled = await cog.handle_message(message)

    assert handled is True
    cog._search_google_map_and_send.assert_awaited_once_with(message.channel, "of rpg forest")
    cog._search_and_send.assert_not_awaited()
    await cog.catalog.close()


@pytest.mark.anyio
async def test_map_result_includes_lightweight_editor_link():
    bot = SimpleNamespace(web_service=SimpleNamespace(public_base_url="https://maps.example"))
    cog = AssetLibraryCog(bot)
    target = SimpleNamespace(send=AsyncMock())
    entry = {
        "id": "forest-1", "type": "map", "name": "Forest Battle Map",
        "description": "A forest map.", "url": "https://images.example/forest.jpg",
        "thumbnail_url": "", "source_page": "https://example.com/forest",
        "artist": "Artist", "license": "Check source", "license_url": "",
        "attribution": "Artist", "system": ["General RPG"], "tags": ["forest"],
    }

    await cog._send_catalog_result(target, entry)

    view = target.send.await_args.kwargs["view"]
    assert view.timeout is None
    editor = next(item for item in view.children if item.label == "Edit Map / Add Tokens")
    assert isinstance(editor, MapEditorLaunchButton)
    assert editor.url is None
    assert editor.style.name == "primary"
    assert editor.image_url == "https://images.example/forest.jpg"
    copy = next(item for item in view.children if item.label == "Copy Image")
    assert isinstance(copy, OriginalMapCopyButton)
    assert copy.image_url == "https://images.example/forest.jpg"
    await cog.catalog.close()

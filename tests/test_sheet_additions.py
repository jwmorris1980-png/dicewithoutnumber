import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.sheets import CharacterSheetCog


def test_sheet_adds_gear_skill_and_natural_language_notes():
    character = {"name": "Mn'Taru", "skills": {}, "equipment": []}

    kind, _ = CharacterSheetCog._apply_sheet_addition(character, "gear", "ancient cyberdeck")
    assert kind == "gear"
    assert character["equipment"] == ["ancient cyberdeck"]

    kind, _ = CharacterSheetCog._apply_sheet_addition(character, "skill", "Notice 1")
    assert kind == "skill"
    assert character["skills"] == {"Notice": 1}

    kind, _ = CharacterSheetCog._apply_sheet_addition(character, "survived", "the reactor accident")
    assert kind == "note"
    assert character["notes"] == ["survived the reactor accident"]


def test_portrait_requires_named_character_when_user_has_multiple_characters():
    db = SimpleNamespace(get_user_characters=lambda _user_id: ["Admiral Fon", "Austin Krow"])
    cog = CharacterSheetCog(SimpleNamespace(db=db))
    ctx = SimpleNamespace(author=SimpleNamespace(id=12), send=AsyncMock())

    selected = asyncio.run(cog._select_portrait_character(ctx))

    assert selected is None
    assert "avoid changing the wrong character" in ctx.send.await_args.args[0]


def test_portrait_named_character_must_belong_to_requester():
    db = SimpleNamespace(get_user_characters=lambda _user_id: ["Admiral Fon", "Austin Krow"])
    cog = CharacterSheetCog(SimpleNamespace(db=db))
    ctx = SimpleNamespace(author=SimpleNamespace(id=12), send=AsyncMock())

    assert asyncio.run(cog._select_portrait_character(ctx, "Admiral Fon")) == "Admiral Fon"
    assert asyncio.run(cog._select_portrait_character(ctx, "Someone Else")) is None


def test_in_character_command_posts_as_active_character_with_portrait():
    sent, created = [], []

    class Webhook:
        async def send(self, content, **kwargs):
            sent.append((content, kwargs))

    class Channel:
        id = 34
        guild = SimpleNamespace(id=56)

        async def webhooks(self):
            return []

        async def create_webhook(self, **_kwargs):
            created.append(_kwargs)
            return Webhook()

    ctx = SimpleNamespace(
        guild=SimpleNamespace(id=56), channel=Channel(),
        author=SimpleNamespace(id=12, display_avatar=SimpleNamespace(url="https://example.test/user.png")),
        message=SimpleNamespace(delete=AsyncMock(), attachments=[]), send=AsyncMock(),
    )
    bot = SimpleNamespace(db=SimpleNamespace(), user=SimpleNamespace(id=99))
    cog = CharacterSheetCog(bot)
    cog._portrait_bytes = AsyncMock(return_value=b"portrait")
    cog.get_active_character_data = AsyncMock(return_value={"name": "Admiral Fon", "portrait_url": "https://example.test/fon.png"})

    asyncio.run(cog.in_character_prefix.callback(cog, ctx, message="*checks the airlock*"))

    assert sent[0][0] == "*checks the airlock*"
    assert sent[0][1]["username"] == "Admiral Fon"
    assert sent[0][1]["allowed_mentions"].everyone is False
    assert created[0]["avatar"] == b"portrait"
    ctx.message.delete.assert_awaited_once()


def test_first_in_character_post_with_image_saves_single_character_portrait():
    saved, sent = [], []

    class Webhook:
        async def send(self, content, **kwargs):
            sent.append((content, kwargs))

    class Channel:
        id = 34
        guild = SimpleNamespace(id=56)

        async def webhooks(self):
            return []

        async def create_webhook(self, **_kwargs):
            return Webhook()

    db = SimpleNamespace(
        get_user_characters=lambda _user_id: ["Admiral Fon"],
        save_character=lambda *args: saved.append(args),
    )
    ctx = SimpleNamespace(
        guild=SimpleNamespace(id=56), channel=Channel(),
        author=SimpleNamespace(id=12, display_avatar=SimpleNamespace(url="https://example.test/user.png")),
        message=SimpleNamespace(
            delete=AsyncMock(), attachments=[SimpleNamespace(url="https://example.test/fon.png")],
        ),
        send=AsyncMock(),
    )
    cog = CharacterSheetCog(SimpleNamespace(db=db, user=SimpleNamespace(id=99)))
    cog._portrait_bytes = AsyncMock(return_value=b"portrait")
    cog.get_active_character_data = AsyncMock(return_value={"name": "Admiral Fon", "system": "SWN"})

    asyncio.run(cog.in_character_prefix.callback(cog, ctx, message="*checks the airlock*"))

    assert saved[0][1] == "Admiral Fon"
    assert sent[0][1]["username"] == "Admiral Fon"

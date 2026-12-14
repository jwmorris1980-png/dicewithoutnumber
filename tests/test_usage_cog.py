import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord import app_commands
from discord.ext import commands

from cogs.usage import UsageCog
from cogs.dice import RollAgainView
from services.database import DatabaseService
from services.roll_shortcuts import handle_roll_shortcut
from services.usage_analytics import UsageAnalytics, read_report
from services.usage_hooks import track_usage


def fixture(tmp_path):
    db = DatabaseService(str(tmp_path / 'test.db'))
    tree = commands.Bot(command_prefix='!', intents=discord.Intents.none()).tree
    async def roll(interaction):
        pass
    tree.add_command(app_commands.Command(name='roll', description='Roll', callback=roll))
    bot = SimpleNamespace(db=db, tree=tree, is_owner=AsyncMock(return_value=False))
    cog = UsageCog(bot, testing=False)
    cog.owner_ids = {1}
    cog.service = UsageAnalytics(db.db_path)
    cog.degraded = False
    bot.get_cog = lambda name: cog if name == 'UsageCog' else None
    return bot, cog


def interaction(user_id=2, event_id=200):
    return SimpleNamespace(id=event_id, user=SimpleNamespace(id=user_id, bot=False),
        response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
        type=discord.InteractionType.application_command, data={'name': 'roll'})


def test_exclusions_and_owner_only_report(tmp_path):
    async def run():
        bot, cog = fixture(tmp_path)
        for user_id in (1, 3):
            if user_id == 3:
                bot.db.set_setting('user:3', 'feature:bot_interactions', 'off')
            await cog.on_interaction(interaction(user_id, user_id))
        automated = interaction(4, 4)
        automated.user.bot = True
        await cog.on_interaction(automated)
        unknown = interaction(5, 5)
        unknown.data = {'name': 'not-a-command-secret'}
        await cog.on_interaction(unknown)
        cog.testing = True
        await cog.on_interaction(interaction(6, 6))
        cog.testing = False
        cog.owner_ids = set()
        await cog.on_interaction(interaction(7, 7))
        assert cog.degraded
        cog.owner_ids = {1}
        cog.exclude_message(10)
        await cog.record(SimpleNamespace(id=10, author=SimpleNamespace(id=10, bot=False)), 'roll')
        assert read_report(bot.db.db_path)['days'][-1]['attempts'] == 0
        denied = interaction()
        await cog.usage.callback(cog, denied)
        assert denied.response.send_message.call_args.kwargs['ephemeral']
        denied.followup.send.assert_not_awaited()
        bot.is_owner.return_value = True
        owner = interaction(1)
        await cog.usage.callback(cog, owner)
        assert owner.response.defer.call_args.kwargs['ephemeral']
        assert owner.followup.send.call_args.kwargs['ephemeral']
        assert len(owner.followup.send.call_args.kwargs['embed'].description) < 4096
    asyncio.run(run())


def test_slash_prefix_and_outcomes_are_deduplicated(tmp_path):
    async def run():
        bot, cog = fixture(tmp_path)
        request = interaction()
        command = bot.tree.get_command('roll')
        await asyncio.gather(cog.on_interaction(request), cog.on_app_command_completion(request, command))
        await cog.on_app_command_completion(request, command)
        ctx = SimpleNamespace(author=SimpleNamespace(id=2, bot=False),
            message=SimpleNamespace(id=201, webhook_id=None), command=SimpleNamespace(qualified_name='roll'))
        await cog.on_command(ctx)
        await cog.on_command_error(ctx, commands.CheckFailure())
        await cog.on_command_error(ctx, commands.CheckFailure())
        error = interaction(9, 202)
        await cog.on_usage_slash_error(error, app_commands.AppCommandError())
        report = read_report(bot.db.db_path)['days'][-1]
        assert (report['users'], report['attempts'], report['returned'], report['rejected'], report['failed']) == (2, 3, 1, 1, 1)
    asyncio.run(run())


def test_shortcuts_buttons_and_webhooks(tmp_path):
    async def run():
        bot, cog = fixture(tmp_path)
        dice = SimpleNamespace(bot=bot, _perform_roll=AsyncMock())
        bot.get_cog = lambda name: cog if name == 'UsageCog' else dice
        bot.get_context = AsyncMock(return_value=object())
        bot.db.set_setting('user:2', 'roll_shortcut', '$')
        message = SimpleNamespace(id=11, author=SimpleNamespace(id=2, bot=False), webhook_id=None, content='$1d20')
        assert await handle_roll_shortcut(bot, message)
        button = interaction(2, 12)
        button.type = discord.InteractionType.component
        view = RollAgainView(dice, 2, '1d20', None, 1)
        await view.children[0].callback(button)
        await cog.on_interaction(button)  # Generic interaction listener must not double-count.
        message.webhook_id = 3
        message.id = 13
        await cog.record(message, 'roll')
        report = read_report(bot.db.db_path)
        assert report['days'][-1]['attempts'] == 2
        assert report['days'][-1]['returned'] == 2
        assert report['days'][-1]['users'] == 1
        assert {f['feature'] for f in report['top_today']} == {'roll again', 'roll shortcut'}
    asyncio.run(run())


def test_analytics_failure_does_not_break_shortcut(tmp_path):
    async def run():
        bot, cog = fixture(tmp_path)
        def broken(*args):
            raise RuntimeError('sensitive text must not be logged')
        cog.service.begin = broken
        dice = SimpleNamespace(_perform_roll=AsyncMock())
        bot.get_cog = lambda name: cog if name == 'UsageCog' else dice
        bot.get_context = AsyncMock(return_value=object())
        bot.db.set_setting('user:2', 'roll_shortcut', '$')
        message = SimpleNamespace(id=11, author=SimpleNamespace(id=2, bot=False), webhook_id=None, content='$1d20')
        assert await handle_roll_shortcut(bot, message)
        dice._perform_roll.assert_awaited_once()
        assert cog.degraded
    asyncio.run(run())


def test_metadata_only_loading_and_personal_install():
    async def run():
        bot = commands.Bot(command_prefix='!', intents=discord.Intents.none())
        await bot.load_extension('cogs.usage')
        assert bot.get_cog('UsageCog').task is None
        payload = bot.tree.get_command('usage').to_dict(bot.tree)
        assert set(payload['integration_types']) == {0, 1}
        assert set(payload['contexts']) == {0, 1, 2}
        await bot.close()
    asyncio.run(run())


def test_failed_registration_cannot_start_orphan_collector():
    async def run():
        bot = SimpleNamespace(wait_until_ready=AsyncMock(), get_cog=lambda name: None)
        cog = UsageCog(bot, testing=False)
        await cog.maintain()
        assert cog.service is None
    asyncio.run(run())


def test_full_startup_command_registry_fits_discord_limit():
    import ast
    from pathlib import Path
    from scripts.sync_global_safe import MockBot, COGS

    async def dummy(interaction):
        pass

    async def run():
        source = ast.parse((Path(__file__).resolve().parents[1] / 'bot.py').read_text(encoding='utf-8'))
        async with MockBot(app_id=1) as bot:
            for node in ast.walk(source):
                if isinstance(node, ast.AsyncFunctionDef):
                    for decorator in node.decorator_list:
                        if isinstance(decorator, ast.Call) and ast.unparse(decorator.func) == 'bot.tree.command':
                            name = next(ast.literal_eval(k.value) for k in decorator.keywords if k.arg == 'name')
                            bot.tree.add_command(app_commands.Command(name=name, description='Test metadata', callback=dummy))
            for module in COGS:
                await bot.load_extension(module)
            assert len(bot.tree.get_commands()) <= 100
            assert bot.get_cog('UsageCog') is not None
            assert bot.get_cog('CharacterLookupCog') is not None
    asyncio.run(run())

import asyncio
from types import SimpleNamespace

from cogs.tickets import TicketCog


class FakeDatabase:
    def __init__(self):
        self.ticket = {"ticket_id": "ticket-1", "user_id": "99", "status": "open"}
        self.messages = []
        self.statuses = []

    def get_setting(self, target, key, default=None):
        return default

    def get_support_ticket(self, ticket_id):
        return self.ticket

    def add_support_ticket_message(self, *args):
        self.messages.append(args)

    def set_support_ticket_status(self, *args):
        self.statuses.append(args)


class FakeTarget:
    def __init__(self):
        self.author = SimpleNamespace(id=1)
        self.responses = []

    async def send(self, message):
        self.responses.append(message)


class FakeReporter:
    def __init__(self, fail=False):
        self.fail = fail
        self.messages = []

    async def send(self, message):
        if self.fail:
            raise RuntimeError("DM unavailable")
        self.messages.append(message)


class FakeBot:
    def __init__(self, reporter):
        self.db = FakeDatabase()
        self.reporter = reporter

    async def application_info(self):
        return SimpleNamespace(owner=SimpleNamespace(id=1))

    def get_user(self, user_id):
        return self.reporter


def test_ticket_close_waits_for_reporter_dm_delivery():
    async def run():
        bot = FakeBot(FakeReporter(fail=True))
        target = FakeTarget()
        await TicketCog(bot)._owner_reply(target, "ticket-1", "Fixed.", close=True)

        assert bot.db.statuses == []
        assert bot.db.messages
        assert "remains open" in target.responses[-1]

    asyncio.run(run())


def test_ticket_close_succeeds_after_reporter_dm_delivery():
    async def run():
        reporter = FakeReporter()
        bot = FakeBot(reporter)
        target = FakeTarget()
        await TicketCog(bot)._owner_reply(target, "ticket-1", "Fixed.", close=True)

        assert reporter.messages
        assert bot.db.statuses == [("ticket-1", "closed")]
        assert "closed" in target.responses[-1]

    asyncio.run(run())


def test_ticket_close_skips_dm_when_reporter_left_originating_server():
    async def run():
        reporter = FakeReporter(fail=True)
        bot = FakeBot(reporter)
        target = FakeTarget()
        cog = TicketCog(bot)

        async def left_server(ticket):
            return True

        cog._reporter_left_ticket_guild = left_server
        await cog._owner_reply(target, "ticket-1", "Fixed.", close=True)

        assert reporter.messages == []
        assert bot.db.statuses == [("ticket-1", "closed")]
        assert "left the originating server" in target.responses[-1]

    asyncio.run(run())

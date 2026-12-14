from types import SimpleNamespace

from cogs.sheets import CharacterSheetCog


class FakeDatabase:
    def __init__(self):
        self.bindings = []
        self.registered = []

    def bind_character(self, user_id, target_id, target_type, character_name):
        self.bindings.append((user_id, target_id, target_type, character_name))

    def register_server_character(self, guild_id, user_id, character_name):
        self.registered.append((guild_id, user_id, character_name))


def test_import_activation_binds_character_to_category_and_registers_roster():
    db = FakeDatabase()
    cog = CharacterSheetCog(SimpleNamespace(db=db))
    target = SimpleNamespace(
        channel=SimpleNamespace(id=34, category_id=56),
        guild=SimpleNamespace(id=78),
    )

    scope = cog._activate_character_for_target(target, 12, "Pavel")

    assert scope == "category"
    assert db.bindings == [(12, 56, "category", "Pavel")]
    assert db.registered == [(78, 12, "Pavel")]

from cogs.campaign import CampaignCog
from cogs.party import PartyCog
from cogs.tracker import TrackerCog


def test_shared_workspace_commands_allow_personal_app_installs():
    for cog in (CampaignCog, PartyCog, TrackerCog):
        assert getattr(cog, "__discord_app_commands_guild_only__", None) is None

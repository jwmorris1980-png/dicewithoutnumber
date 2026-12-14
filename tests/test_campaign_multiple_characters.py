from types import SimpleNamespace

from cogs.campaign import CampaignCog


def test_same_player_can_add_multiple_characters_to_campaign():
    cog = CampaignCog(SimpleNamespace())
    campaign = {"players": {}}

    assert cog._add_campaign_character(campaign, 12, "Player", {"name": "Austin Krow", "hp": 8})
    assert cog._add_campaign_character(campaign, 12, "Player", {"name": "Unknown Operator", "hp": 6})

    assert len(campaign["players"]) == 2
    assert {player["char_name"] for player in campaign["players"].values()} == {
        "Austin Krow",
        "Unknown Operator",
    }


def test_rejoining_same_character_refreshes_instead_of_duplicating():
    cog = CampaignCog(SimpleNamespace())
    campaign = {"players": {}}

    assert cog._add_campaign_character(campaign, 12, "Player", {"name": "Austin Krow", "hp": 8})
    assert not cog._add_campaign_character(campaign, 12, "Player", {"name": "Austin Krow", "hp": 10})

    assert len(campaign["players"]) == 1
    assert next(iter(campaign["players"].values()))["max_hp"] == 10

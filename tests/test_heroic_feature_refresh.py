import pytest
from playwright.sync_api import Page
from services.heroic4e_share import read_cards

@pytest.mark.parametrize("usage,missing", [("Feature", False), ("Encounter", False), ("Feature", True)])
def test_empty_feature_does_not_block_ready_power_cards(monkeypatch, usage, missing):
    html = """<div class="power-card"><span class="power-card-name">Attack</span>
    <div class="power-card-field"><span class="field-label">Attack:</span>
    <span class="field-value field-value--computed">Wis (+3) vs. Reflex</span></div></div>"""
    if not missing:
        html += f"""<div class="power-card"><span class="power-card-name">Placeholder</span>
        <span class="power-card-usage">{usage}</span></div>"""
    monkeypatch.setattr(Page, "goto", lambda page, *args, **kwargs: page.set_content(html))
    wait = Page.wait_for_function
    monkeypatch.setattr(Page, "wait_for_function", lambda page, fn, **kwargs:
                        wait(page, fn, arg=kwargs.get("arg"), timeout=500))
    if usage == "Feature" and not missing:
        cards = read_cards("fixture", ["Attack", "Placeholder"])
        assert cards[0]["fields"]["Attack"] == "Wis (+3) vs. Reflex"
    else:
        with pytest.raises(ValueError, match="did not finish loading"):
            read_cards("fixture", ["Attack", "Placeholder"])

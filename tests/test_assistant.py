from types import SimpleNamespace

from cogs.assistant import AssistantCog


def test_character_count_comes_from_database_context():
    cog = AssistantCog(SimpleNamespace())
    answer = cog._verified_answer(
        "How many characters do I have?",
        {
            "saved_characters": ["Austin Krow", "Unknown Operator"],
            "server_characters": ["Unknown Operator", "Austin Krow"],
        },
    )

    assert "exactly **2 saved characters**" in answer
    assert "exactly **2** of them" in answer
    assert "25479" not in answer


def test_import_problem_uses_verified_guidance_without_ai():
    cog = AssistantCog(SimpleNamespace())
    answer = cog._verified_answer(
        "I cannot import my sheet",
        {"saved_characters": [], "server_characters": []},
    )

    assert "/importsheet" in answer
    assert "Anyone with the link" in answer


def test_voice_map_request_routes_to_map_search():
    cog = AssistantCog(SimpleNamespace())
    assert cog._asset_request("find me a forest map") == ("map", "forest")


def test_rpg_dungeon_picture_routes_to_image_search():
    cog = AssistantCog(SimpleNamespace())
    assert cog._asset_request("show me a picture of an RPG dungeon") == ("google_image", "rpg dungeon")


def test_voice_portrait_request_routes_to_portrait_search():
    cog = AssistantCog(SimpleNamespace())
    assert cog._asset_request("can you find me a character portrait of a cyberpunk hacker") == (
        "portrait",
        "cyberpunk hacker",
    )


def test_picture_request_routes_to_google_image_search():
    cog = AssistantCog(SimpleNamespace())
    assert cog._asset_request("show me a picture of a cyberpunk street") == (
        "google_image",
        "cyberpunk street",
    )


def test_see_photo_request_routes_to_google_image_search():
    cog = AssistantCog(SimpleNamespace())
    assert cog._asset_request("can I see a photo of a lunar base") == (
        "google_image",
        "lunar base",
    )


def test_general_question_fallback_provides_web_search_link():
    cog = AssistantCog(SimpleNamespace())
    answer = cog._fallback(
        "what is the capital of France?",
        {"saved_characters": [], "server_characters": []},
    )

    assert "google.com/search" in answer
    assert "capital+of+France" in answer

from types import SimpleNamespace

from cogs.sheets import CharacterSheetCog


def test_reference_workbook_gets_a_specific_non_character_error():
    error = (
        "Could not parse any visible sheet tab. "
        "xlsx: This does not contain enough labeled character data to import. "
        "| gid 0: This doesn't look like a supported character sheet "
        "(Missing 'Name' label in B2)."
    )

    message = CharacterSheetCog(SimpleNamespace())._sheet_import_error(error)

    assert "not a supported character sheet" in message
    assert "reference or index workbook" in message
    assert "Anyone with the link" not in message


def test_access_or_download_error_keeps_recovery_guidance():
    message = CharacterSheetCog(SimpleNamespace())._sheet_import_error(
        "Could not parse any visible sheet tab. gid 0: download status 403"
    )

    assert "Anyone with the link" in message

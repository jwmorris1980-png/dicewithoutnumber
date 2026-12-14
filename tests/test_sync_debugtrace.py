from scripts.sync_global_safe import OWNER_DEBUG_COMMANDS


def test_safe_global_sync_includes_owner_command_trace_debugger():
    assert OWNER_DEBUG_COMMANDS == [{
        "name": "debugtrace",
        "description": "Show recent command traces (bot owner only).",
        "type": 1,
        "options": [{
            "name": "limit",
            "description": "Number of recent records (1-20)",
            "type": 4,
            "required": False,
        }],
    }]

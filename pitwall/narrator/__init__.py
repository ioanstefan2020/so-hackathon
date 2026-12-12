"""Pitwall narrator: turn C2 findings and C4 action results into C3 messages (task I4.1)."""

from __future__ import annotations

from typing import Any

from pitwall.model import Finding
from pitwall.narrator.claude import rewrite_message
from pitwall.narrator.templates import explain_why, narrate_action, narrate_finding


def narrate(
    finding: Finding | dict[str, Any],
    audience: str = "trader",
    *,
    use_claude: bool = False,
    client: Any = None,
) -> dict[str, Any]:
    """Render a C2 finding into a C3 message, optionally polished by Claude."""
    msg = narrate_finding(finding, audience=audience)
    if use_claude:
        return rewrite_message(finding, msg, client=client)
    return msg


__all__ = ["narrate", "narrate_finding", "narrate_action", "explain_why", "rewrite_message"]

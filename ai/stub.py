"""AI / assistant (Stage 1 stub).

Stage 1 does not include an AI backend. This placeholder defines where the
assistant logic will live once added in a later stage.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("ma9ic.ai")


class Assistant:
    """Placeholder assistant.

    Responds to a recognised intent with a canned reply until a real AI backend
    is wired in.
    """

    def __init__(self) -> None:
        logger.info("Assistant initialised (Stage 1 stub - no AI backend yet)")

    def handle(self, text: str) -> str:
        """Return a placeholder response for any input."""
        logger.debug("Assistant.handle(%r) - stub", text)
        return "I heard you, but the AI assistant is not implemented in Stage 1."

    def close(self) -> None:
        pass

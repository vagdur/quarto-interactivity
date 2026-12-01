"""pyslides: run local Python callbacks from clicks in Quarto revealjs presentations.

In your ``handlers.py``::

    from pyslides import action, state

    @action
    def summarize(n: int = 10):
        return f"<b>{n}</b>"
"""

from .registry import action, state, on_reset, Registry
from .results import Image

__all__ = ["action", "state", "on_reset", "Image", "Registry"]
__version__ = "0.1.0"

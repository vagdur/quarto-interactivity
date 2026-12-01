"""Convert action return values into JSON payloads for the browser."""

from __future__ import annotations

import base64
import html
import io
import math
from dataclasses import dataclass
from typing import Any

import matplotlib

matplotlib.use("Agg")  # never open GUI windows from the server

import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.axes import Axes  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

DEFAULT_DPI = 150


@dataclass
class Image:
    """Raw image bytes to display, e.g. ``Image(png_bytes)``."""

    data: bytes
    mime: str = "image/png"


def _finite(v: float) -> float | None:
    return float(v) if math.isfinite(v) else None


def axes_metadata(fig: Figure, ax: Axes) -> dict[str, Any]:
    """Describe where ``ax`` sits in the rendered image and its data limits.

    Must be called *after* the figure has been drawn so that layout engines
    and fixed aspect ratios have been applied.

    ``left/right/top/bottom`` are fractions of the image measured from the
    top-left corner (browser convention).
    """
    pos = ax.get_position()  # figure fraction, origin bottom-left
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    return {
        "index": fig.axes.index(ax),
        "left": pos.x0,
        "right": pos.x1,
        "top": 1.0 - pos.y1,
        "bottom": 1.0 - pos.y0,
        "xlim": [_finite(x0), _finite(x1)],
        "ylim": [_finite(y0), _finite(y1)],
        "xscale": ax.get_xscale(),
        "yscale": ax.get_yscale(),
    }


def figure_to_payload(fig: Figure, dpi: int = DEFAULT_DPI) -> dict[str, Any]:
    buf = io.BytesIO()
    # NOTE: no bbox_inches="tight": it crops the image and would break the
    # mapping from pixel to data coordinates.
    fig.savefig(buf, format="png", dpi=dpi)
    width, height = (fig.get_size_inches() * dpi).round().astype(int)
    target = getattr(fig, "pyslides_axes", None) or (fig.axes[0] if fig.axes else None)
    payload: dict[str, Any] = {
        "kind": "figure",
        "src": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii"),
        "width": int(width),
        "height": int(height),
        "axes": axes_metadata(fig, target) if target is not None else None,
    }
    return payload


def to_payload(result: Any) -> dict[str, Any]:
    """Turn whatever an action returned into a JSON-serialisable dict."""
    if result is None:
        return {"kind": "none"}
    if isinstance(result, Axes):
        result = result.figure
    if isinstance(result, Figure):
        try:
            return figure_to_payload(result)
        finally:
            plt.close(result)
    if isinstance(result, Image):
        src = f"data:{result.mime};base64," + base64.b64encode(result.data).decode("ascii")
        return {"kind": "html", "html": f'<img src="{src}">'}
    if isinstance(result, str):
        return {"kind": "html", "html": result}
    if hasattr(result, "_repr_html_"):  # pandas DataFrames, Styler, etc.
        return {"kind": "html", "html": result._repr_html_()}
    return {"kind": "html", "html": f"<pre>{html.escape(repr(result))}</pre>"}

import base64
import io

import matplotlib.pyplot as plt
import numpy as np
import pytest
from matplotlib.image import imread

from pyslides.results import Image, to_payload


def to_data(meta, fx, fy):
    """Python mirror of the JS pixel -> data conversion in pyslides.js."""
    u = (fx - meta["left"]) / (meta["right"] - meta["left"])
    v = (meta["bottom"] - fy) / (meta["bottom"] - meta["top"])

    def interp(lim, scale, t):
        a, b = lim
        if scale == "log":
            return 10 ** (np.log10(a) + t * (np.log10(b) - np.log10(a)))
        return a + t * (b - a)

    return interp(meta["xlim"], meta["xscale"], u), interp(meta["ylim"], meta["yscale"], v)


def render(fig):
    payload = to_payload(fig)
    png = base64.b64decode(payload["src"].split(",", 1)[1])
    return payload, imread(io.BytesIO(png))


def test_none_and_html():
    assert to_payload(None) == {"kind": "none"}
    assert to_payload("<b>x</b>") == {"kind": "html", "html": "<b>x</b>"}
    assert "&lt;" in to_payload([1, "<"])["html"]


def test_repr_html_and_image():
    class T:
        def _repr_html_(self):
            return "<table></table>"

    assert to_payload(T())["html"] == "<table></table>"
    assert to_payload(Image(b"abc"))["html"].startswith('<img src="data:image/png;base64,')


def test_image_size_matches_metadata():
    fig, ax = plt.subplots(figsize=(4, 3))
    payload, img = render(fig)
    assert img.shape[:2] == (payload["height"], payload["width"])


@pytest.mark.parametrize("scale", ["linear", "log"])
def test_pixel_to_data_roundtrip(scale):
    """Draw known points as pure red pixels; locate them in the PNG; map back."""
    fig, ax = plt.subplots(figsize=(6, 4))
    ax.set_xscale(scale)
    ax.set_yscale(scale)
    lims = (1, 100)
    ax.set_xlim(*lims)
    ax.set_ylim(*lims)
    ax.set_title("title shifts the axes")
    fig.tight_layout()  # layout engines must be accounted for
    target = (10.0, 50.0)
    ax.plot([target[0]], [target[1]], "s", color=(1, 0, 0), ms=3, mew=0)
    payload, img = render(fig)
    meta = payload["axes"]

    red = (img[..., 0] > 0.9) & (img[..., 1] < 0.1) & (img[..., 2] < 0.1)
    rows, cols = np.nonzero(red)
    # pixel centres -> fractions of the image (top-left origin, like the browser)
    fx = (cols.mean() + 0.5) / img.shape[1]
    fy = (rows.mean() + 0.5) / img.shape[0]
    x, y = to_data(meta, fx, fy)
    tol = 0.02 if scale == "linear" else 0.02 * target[0]
    assert x == pytest.approx(target[0], rel=0.03, abs=tol)
    assert y == pytest.approx(target[1], rel=0.03)


def test_fixed_aspect_and_target_axes():
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(8, 3))
    a2.set_aspect("equal")
    a2.set_xlim(0, 1)
    a2.set_ylim(0, 1)
    fig.pyslides_axes = a2
    payload, _ = render(fig)
    meta = payload["axes"]
    assert meta["index"] == 1
    # equal aspect: the axes box is square in pixels
    w = (meta["right"] - meta["left"]) * payload["width"]
    h = (meta["bottom"] - meta["top"]) * payload["height"]
    assert w == pytest.approx(h, rel=0.01)


def test_inverted_axis():
    fig, ax = plt.subplots()
    ax.set_xlim(10, 0)
    payload, _ = render(fig)
    meta = payload["axes"]
    x, _ = to_data(meta, meta["left"], meta["bottom"])
    assert x == pytest.approx(10)

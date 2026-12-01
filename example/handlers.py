"""Python callbacks for talk.qmd. Edit and save: the server reloads this file automatically."""

import platform
from datetime import datetime
from html import escape

import matplotlib.pyplot as plt
import numpy as np

from pyslides import action, on_reset, state


# --- Slide: buttons and text inputs -------------------------------------------
@action
def greet(name: str = "world", excited: bool = False):
    mark = "!" if excited else "."
    return (
        f"<p>Hello, <b>{escape(name)}</b>{mark}</p>"
        f"<p><small>Python {platform.python_version()} at {datetime.now():%H:%M:%S}</small></p>"
    )


# --- Slide: slider -> matplotlib --------------------------------------------
@action
def wave(freq: float = 1.0, color: str = "C0"):
    x = np.linspace(0, 2 * np.pi, 400)
    fig, ax = plt.subplots(figsize=(8, 3.5))
    ax.plot(x, np.sin(freq * x), color=color, lw=2)
    ax.set_ylim(-1.2, 1.2)
    ax.set_title(f"sin({freq:g} x)")
    fig.tight_layout()
    return fig


# --- Slides: click N points, analyse, plot on the next slide ----------------
@action
def empty_axes():
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 10)
    ax.grid(alpha=0.3)
    ax.set_xlabel("x")
    ax.set_ylabel("y")
    fig.tight_layout()
    return fig


@action
def analyse(points):
    pts = np.asarray(points, dtype=float)
    x, y = pts[:, 0], pts[:, 1]
    slope, intercept = np.polyfit(x, y, 1)
    residuals = y - (slope * x + intercept)
    state["points"] = pts
    state["fit"] = (slope, intercept)
    state["residuals"] = residuals
    return (
        f"Fitted <code>y = {slope:.2f} x + {intercept:.2f}</code>, "
        f"RMS residual {np.sqrt(np.mean(residuals**2)):.2f}. Next slide &rarr;"
    )


@action
def show_fit():
    if "fit" not in state:
        return "<p><i>Click the points on the previous slide first.</i></p>"
    pts, (slope, intercept), res = state["points"], state["fit"], state["residuals"]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 4))
    xs = np.linspace(0, 10, 2)
    ax1.scatter(pts[:, 0], pts[:, 1], s=60, zorder=3)
    ax1.plot(xs, slope * xs + intercept, "C1", lw=2)
    ax1.set(xlim=(0, 10), ylim=(0, 10), title="Least-squares fit")
    ax2.bar(range(1, len(res) + 1), res, color="C2")
    ax2.axhline(0, color="k", lw=0.8)
    ax2.set(title="Residuals", xlabel="point")
    fig.tight_layout()
    return fig


@on_reset
def _cleared():
    print("state cleared")


# --- Slide: live figure (Python redraws on every click) ---------------------
@action
def live_mean(points=()):
    fig, ax = plt.subplots(figsize=(7, 4))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.set_aspect("equal")
    if points:
        pts = np.asarray(points)
        ax.scatter(pts[:, 0], pts[:, 1], s=40)
        cx, cy = pts.mean(axis=0)
        ax.scatter([cx], [cy], marker="x", s=200, color="C3", lw=3)
        ax.set_title(f"{len(pts)} points, centroid ({cx:.2f}, {cy:.2f})")
    else:
        ax.set_title("Click anywhere")
    return fig


@action
def summary_table(points=()):
    rows = "".join(f"<tr><td>{i}</td><td>{x:.2f}</td><td>{y:.2f}</td></tr>" for i, (x, y) in enumerate(points, 1))
    return f"<table><tr><th>#</th><th>x</th><th>y</th></tr>{rows}</table>"


# --- Slide: errors are shown on the slide -----------------------------------
@action
def broken():
    return 1 / 0

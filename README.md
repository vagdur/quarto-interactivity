# pyslides

Run real Python on the presenter's machine from clicks in a Quarto revealjs deck:
buttons, sliders and other inputs, and **clicks inside a matplotlib axes**. Results
(HTML or matplotlib figures) are shown back on the slides.

It has two parts:

- **`_extensions/pyslides/`**: a Quarto revealjs plugin (JS + CSS). It turns
  `.py-*` spans and divs into controls. Its colours come from the deck's theme.
- **`pyslides` Python package**: a local server that serves the rendered deck
  and runs the functions in your `handlers.py`.

It only works when the deck is served by `pyslides serve`. Opened any other way,
the deck still renders and controls show "Python server not connected".

## Adding it to an existing presentation

1. **Install the Quarto extension** in the deck's folder (or its project root):

   ```powershell
   quarto add vagdur/quarto-interactivity
   ```

   You can also copy `_extensions/pyslides/` next to your `.qmd`.

2. **Enable it** in the deck's YAML. Your existing theme and options stay as they are:

   ```yaml
   format:
     revealjs:
       theme: [default, our-org.scss]
   revealjs-plugins:
     - pyslides
   ```

3. **Install the Python package** into the environment that runs the deck:

   ```powershell
   uv add git+https://github.com/vagdur/quarto-interactivity
   ```

   Or use `pip install -e path\to\quarto-interactivity`.

4. **Write `handlers.py`** next to the `.qmd` (see below), then present with:

   ```powershell
   pyslides serve talk.qmd
   ```

   This renders the deck, serves it with the Python API on
   http://127.0.0.1:8765 and opens the browser. Options: `--no-render`,
   `--handlers other.py`, `--port 0` (picks a free port), `--no-browser`, and
   `--html path` if the rendered file is in a project `output-dir` that wasn't
   detected.

`handlers.py` is reloaded automatically when you save it. Re-render (re-run
the command) only when the `.qmd` changes.

## Writing handlers

```python
from pyslides import action, state, on_reset
import matplotlib.pyplot as plt

@action
def greet(name: str = "world"):          # args come from inputs, by name
    return f"<b>Hello {name}</b>"        # str -> inserted as HTML

@action
def wave(freq: float = 1.0):             # annotations convert the values
    fig, ax = plt.subplots()
    ...
    return fig                           # Figure/Axes -> image

@action
def analyse(points):                     # list of (x, y) in data coordinates
    state["result"] = expensive(points)  # `state` is shared between calls and slides
    return "done"
```

Return values:

| Return value | What the slide shows |
|---|---|
| `str` | inserted as HTML |
| matplotlib `Figure` or `Axes` | a PNG image |
| object with `_repr_html_` (for example a pandas DataFrame) | its HTML |
| `pyslides.Image(bytes, mime)` | that image |
| `None` | nothing changes |

Other values are shown as their `repr`. If an action raises, the error and
its traceback appear on the slide and in the terminal.

Arguments that a function doesn't declare are ignored, unless it takes `**kwargs`.

## Markup in the `.qmd`

**Output area.** It is filled by buttons, inputs or figures. With
`on="enter"` it re-runs its action every time the slide is shown; `on="load"`
runs it only the first time.

```markdown
::: {#out .py-output action="summary" on="enter"}
:::
```

**Button.** It calls `action` with the values of all inputs on the same slide
(or in an enclosing `::: {.py-form}`) and renders the result into `target`.
Other attributes are passed as arguments, e.g. `size=3`. Without `action`, the
button re-runs its targets' own actions. With `reset=""`, it first clears
`state` and all clicked points.

```markdown
[Compute]{.py-button action="summary" target="out"}
```

**Inputs.** `type` can be `text` (the default), `range`, `number`,
`checkbox` or `select` (with `options="a,b,c"`). With a `target`, the targets
re-run live whenever the value changes.

```markdown
[]{.py-input name="n" type="range" min=1 max=50 value=10 label="N" target="out"}
```

**Clickable figure.**

```markdown
::: {#pick .py-figure action="draw_axes" clicks=5 on-complete="analyse" target="msg"}
:::
```

- `action` draws the figure. It receives `points` (the clicks so far) if it
  declares that argument.
- Each click inside the axes is converted to data coordinates. Linear and log
  scales are supported, as are inverted axes, fixed aspect ratios and
  `tight_layout`/`constrained_layout`. Clicks outside the axes are ignored.
- `clicks=N`: once N points are clicked, `on-complete` runs with `points`.
  Without `clicks`, there is no limit.
- `on-click="fn"`: runs on every click with all points so far.
- `live="true"`: re-runs `action` on every click so Python can redraw the plot.
  `markers="false"` hides the browser-drawn dots.
- Results go to `target`, or under the figure if no target is given. The bar
  under the figure has a click counter and a **Reset** button.
- With several axes, the first one receives the clicks. Set
  `fig.pyslides_axes = ax` to choose another.
- Do **not** save figures with `bbox_inches="tight"`: cropping breaks the
  mapping from pixels to data coordinates. pyslides already avoids this for
  the figures it renders.

To put results from one slide on the next one, store them in `state` and use
an `on="enter"` output on the next slide. `example/talk.qmd` does this.

### Sizing

Images are capped at 470px tall so they fit below a slide title. To change
that per element, set a CSS variable:

```markdown
::: {#big .py-output action="plot" style="--py-max-height: 600px"}
:::
```

### Options (deck YAML)

```yaml
pyslides:
  indicator: false   # hide the connection dot (top-left; click it to reconnect)
```

### JavaScript

For custom scripts in the deck, `PySlides.call("action", {args: {...}, points: [...]})`
returns the JSON result.

## Example and development

```powershell
uv sync
```

```powershell
uv run pyslides serve example/talk.qmd
```

```powershell
uv run pytest
```

`_quarto.yml` at the repo root makes the repo a Quarto project, so that
`example/` can find `_extensions/` at the root.

## Security

The server is meant for presenting from your own machine.

- **Local only.** It listens on `127.0.0.1` by default, so other machines
  can't reach it. Passing `--host 0.0.0.0` or another address exposes it to
  your network. Don't do that on shared Wi-Fi.
- **Your code runs.** `handlers.py` is ordinary Python running with your user
  rights. Only serve handlers you trust. Requests can only call `@action`
  functions; they can't run arbitrary code.
- **Other web pages are refused.** Any site open in your browser can send
  requests to `127.0.0.1`. To stop them from calling actions or reading files,
  the server rejects:
  - requests whose `Host` isn't `127.0.0.1`, `localhost` or `[::1]` on the
    server's port (this blocks DNS rebinding);
  - API calls whose `Origin` is a different site;
  - API calls whose `Content-Type` isn't `application/json`. Browsers must
    then ask permission first, which the server never gives.

  The deck must therefore be opened from the pyslides server itself. Hosting
  the deck elsewhere and calling the server cross-origin is not supported.
- **Escape user input.** Returned strings are inserted as HTML. If a handler
  echoes text typed into an input, escape it with `html.escape`.
- **Everything in the folder is served.** The server serves the whole folder
  that holds the rendered HTML, including `handlers.py` and data files. That
  is only visible locally, but don't keep secrets there.

## Notes

- Actions run one at a time, because matplotlib isn't thread-safe. Keep
  slow work in `on-complete` handlers rather than in live redraws.
- It works alongside Jupyter-widget cells, because the plugin only touches
  `.py-*` elements.

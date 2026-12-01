/*
 * pyslides — call local Python functions from a Quarto revealjs deck.
 *
 * Markup (written as Pandoc spans/divs in the .qmd):
 *   [Label]{.py-button action="name" target="outId"}       run action, show result in #outId
 *   []{.py-input name="n" type="range" min=1 max=10 value=5 target="outId"}
 *   ::: {#outId .py-output action="name" on="enter"} :::   re-run when the slide is shown
 *   ::: {#fig .py-figure action="draw" clicks=5 on-complete="analyse" target="outId"} :::
 *
 * Pandoc writes attributes it knows from HTML (name, type, action, target, ...)
 * as-is and prefixes the rest with "data-", so we always read both spellings.
 */
(function () {
  "use strict";

  // Attributes with meaning to pyslides; every other attribute on a button /
  // output / figure is passed to the Python function as a keyword argument.
  const RESERVED = new Set([
    "class", "id", "style", "action", "target", "on", "clicks", "on-click",
    "on-complete", "live", "label", "markers", "reset", "name", "type", "min",
    "max", "step", "value", "options", "lang", "dir", "title",
  ]);

  const base = ""; // always same origin: the server refuses cross-origin calls

  // Reveal's speaker view loads the deck twice more in iframes (current and
  // upcoming slide) with ?receiver in the URL. Those copies must never call
  // Python: they would run the next slide's actions early, and every action
  // several times against the same shared state.
  const PREVIEW = new URLSearchParams(window.location.search).has("receiver");
  const PREVIEW_TEXT = "Python output appears in the main presentation window.";
  let connected = false;
  let deck = null;

  // ---------------------------------------------------------------- utils
  function attr(el, key, fallback = null) {
    if (el.hasAttribute("data-" + key)) return el.getAttribute("data-" + key);
    if (el.hasAttribute(key)) return el.getAttribute(key);
    return fallback;
  }

  function extraArgs(el) {
    const args = {};
    for (const { name, value } of Array.from(el.attributes)) {
      const key = name.startsWith("data-") ? name.slice(5) : name;
      if (!RESERVED.has(key) && !key.startsWith("py-")) args[key.replace(/-/g, "_")] = value;
    }
    return args;
  }

  function slideOf(el) {
    return el.closest("section") || document.body;
  }

  /** Values of all .py-input controls in the element's form or slide. */
  function inputValues(el) {
    const scope = el.closest(".py-form") || slideOf(el);
    const values = {};
    scope.querySelectorAll(".py-input [data-py-name]").forEach((input) => {
      values[input.dataset.pyName] = readInput(input);
    });
    return values;
  }

  function readInput(input) {
    if (input.type === "checkbox") return input.checked;
    if (input.type === "range" || input.type === "number") {
      return input.value === "" ? null : Number(input.value);
    }
    return input.value;
  }

  function targets(el) {
    const t = attr(el, "target");
    if (!t) return [];
    return t.split(/[\s,]+/).filter(Boolean)
      .map((id) => document.getElementById(id))
      .filter(Boolean);
  }

  function stopReveal(el) {
    // Keep Reveal from treating typing/clicks in controls as navigation.
    ["keydown", "keyup", "keypress", "pointerdown", "mousedown", "touchstart", "wheel"].forEach((ev) =>
      el.addEventListener(ev, (e) => e.stopPropagation())
    );
  }

  // ------------------------------------------------------------- network
  async function call(action, payload) {
    if (PREVIEW) return { kind: "none" };
    const resp = await fetch(base + "/pyslides/call/" + encodeURIComponent(action), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
    let body;
    try {
      body = await resp.json();
    } catch (e) {
      body = { error: `HTTP ${resp.status} (no JSON reply - is this the pyslides server?)` };
    }
    if (!resp.ok && !body.error) body.error = `HTTP ${resp.status}`;
    return body;
  }

  async function ping() {
    try {
      const resp = await fetch(base + "/pyslides/ping", { cache: "no-store" });
      const body = await resp.json();
      return body && body.ok ? body : null;
    } catch (e) {
      return null;
    }
  }

  // ------------------------------------------------------------ rendering
  function renderError(el, body) {
    el.innerHTML = "";
    const box = document.createElement("div");
    box.className = "py-error";
    const msg = document.createElement("strong");
    msg.textContent = body.error || "Error";
    box.appendChild(msg);
    if (body.traceback) {
      const det = document.createElement("details");
      const sum = document.createElement("summary");
      sum.textContent = "Traceback";
      const pre = document.createElement("pre");
      pre.textContent = body.traceback;
      det.append(sum, pre);
      box.appendChild(det);
    }
    el.appendChild(box);
  }

  /** Put an action's result into a .py-output (or any) element. */
  function renderInto(el, body) {
    if (body.error) return renderError(el, body);
    if (body.kind === "none") return;
    if (el.classList.contains("py-figure")) return renderFigure(el, body);
    if (body.kind === "figure") {
      el.innerHTML = "";
      const img = document.createElement("img");
      img.src = body.src;
      img.className = "py-image";
      el.appendChild(img);
    } else if (body.kind === "html") {
      el.innerHTML = body.html;
    }
  }

  /** Run an action and render into el, ignoring responses that arrive out of order. */
  async function runInto(el, action, payload) {
    if (PREVIEW) return;
    if (!connected) {
      renderError(el, { error: "Python server not connected - start the deck with `pyslides serve`." });
      return;
    }
    const seq = (el._pySeq = (el._pySeq || 0) + 1);
    el.classList.add("py-busy");
    let body;
    try {
      body = await call(action, payload);
    } catch (e) {
      body = { error: "Request failed: " + e.message };
    }
    if (seq !== el._pySeq) return; // a newer request superseded this one
    el.classList.remove("py-busy");
    renderInto(el, body);
    return body;
  }

  /** (Re)run the action belonging to an output/figure element. */
  function refresh(el, extra) {
    if (el.classList.contains("py-figure")) return refreshFigure(el);
    const action = attr(el, "action");
    if (!action) return;
    return runInto(el, action, { args: { ...inputValues(el), ...extraArgs(el), ...(extra || {}) } });
  }

  // --------------------------------------------------------------- inputs
  function setupInput(span) {
    const name = attr(span, "name");
    const type = attr(span, "type", "text");
    const label = attr(span, "label") || span.textContent.trim();
    span.textContent = "";
    let input;
    if (type === "select") {
      input = document.createElement("select");
      (attr(span, "options") || "").split(",").map((s) => s.trim()).filter(Boolean).forEach((opt) => {
        const o = document.createElement("option");
        o.value = o.textContent = opt;
        input.appendChild(o);
      });
    } else {
      input = document.createElement("input");
      input.type = type;
      for (const k of ["min", "max", "step"]) {
        const v = attr(span, k);
        if (v !== null) input.setAttribute(k, v);
      }
    }
    const value = attr(span, "value");
    if (value !== null) {
      if (type === "checkbox") input.checked = !["false", "0", "no", ""].includes(value.toLowerCase());
      else input.value = value;
    }
    input.dataset.pyName = name;
    stopReveal(input);

    const wrap = document.createElement("label");
    if (label) {
      const text = document.createElement("span");
      text.className = "py-input-label";
      text.textContent = label;
      wrap.appendChild(text);
    }
    wrap.appendChild(input);
    let readout = null;
    if (type === "range") {
      readout = document.createElement("span");
      readout.className = "py-input-value";
      readout.textContent = input.value;
      wrap.appendChild(readout);
    }
    span.appendChild(wrap);

    // Live update of targets while dragging; requests are coalesced by runInto.
    const liveEvent = type === "range" || type === "text" || type === "number" ? "input" : "change";
    let timer = null;
    input.addEventListener(liveEvent, () => {
      if (readout) readout.textContent = input.value;
      const outs = targets(span);
      if (!outs.length) return;
      clearTimeout(timer);
      timer = setTimeout(() => outs.forEach((o) => refresh(o)), type === "text" ? 300 : 30);
    });
  }

  // -------------------------------------------------------------- buttons
  function setupButton(span) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = span.className.replace(/\bpy-button\b/, "").trim() + " py-button";
    button.innerHTML = span.innerHTML;
    for (const { name, value } of Array.from(span.attributes)) {
      if (name !== "class") button.setAttribute(name, value);
    }
    span.replaceWith(button);
    stopReveal(button);

    button.addEventListener("click", async () => {
      if (PREVIEW) return;
      const action = attr(button, "action");
      const outs = targets(button);
      const args = { ...inputValues(button), ...extraArgs(button) };
      if (attr(button, "reset") !== null) {
        await fetch(base + "/pyslides/reset", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        }).catch(() => {});
        document.querySelectorAll(".py-figure").forEach(resetFigure);
      }
      if (action) {
        if (outs.length) {
          button.disabled = true;
          try {
            await Promise.all(outs.map((o) => runInto(o, action, { args })));
          } finally {
            button.disabled = false;
          }
        } else if (connected) {
          const body = await call(action, { args });
          if (body.error) console.error("[pyslides]", body.error, body.traceback || "");
        }
      } else {
        // No action: re-run the targets' own actions with this button's inputs.
        outs.forEach((o) => refresh(o, args));
      }
    });
  }

  // -------------------------------------------------------------- figures
  // State lives on the element: el._py = {points, meta, img, overlay, done}
  function setupFigure(el) {
    el.innerHTML = "";
    const frame = document.createElement("div");
    frame.className = "py-figure-frame";
    const img = document.createElement("img");
    img.className = "py-image";
    img.draggable = false;
    const overlay = document.createElement("div");
    overlay.className = "py-overlay";
    frame.append(img, overlay);

    const bar = document.createElement("div");
    bar.className = "py-figure-bar";
    const status = document.createElement("span");
    status.className = "py-figure-status";
    const reset = document.createElement("button");
    reset.type = "button";
    reset.className = "py-figure-reset";
    reset.textContent = "Reset";
    reset.title = "Clear the clicked points";
    bar.append(status, reset);

    const message = document.createElement("div");
    message.className = "py-figure-message";

    el.append(frame, bar, message);
    el._py = { points: [], meta: null, img, overlay, status, message, rendered: false, frame };

    stopReveal(frame);
    stopReveal(reset);
    frame.addEventListener("click", (e) => onFigureClick(el, e));
    reset.addEventListener("click", () => {
      resetFigure(el);
      refreshFigure(el);
    });
    updateStatus(el);
  }

  function maxClicks(el) {
    const n = parseInt(attr(el, "clicks", "0"), 10);
    return Number.isFinite(n) && n > 0 ? n : Infinity;
  }

  function isLive(el) {
    const v = attr(el, "live");
    return v !== null && !["false", "0", "no"].includes(v.toLowerCase());
  }

  function updateStatus(el) {
    const st = el._py;
    const n = maxClicks(el);
    if (!st.meta) {
      st.status.textContent = "";
      return;
    }
    st.status.textContent = n === Infinity
      ? `${st.points.length} point${st.points.length === 1 ? "" : "s"}`
      : st.points.length >= n
        ? `${n} / ${n} points - done`
        : `Click in the plot: ${st.points.length} / ${n}`;
    el.classList.toggle("py-done", st.points.length >= n);
  }

  function resetFigure(el) {
    if (!el._py) return;
    el._py.points = [];
    el._py.overlay.innerHTML = "";
    el._py.message.innerHTML = "";
    el._py.rendered = el._py.requested = false; // re-render on next visit
    updateStatus(el);
  }

  function renderFigure(el, body) {
    const st = el._py;
    if (body.kind !== "figure") {
      st.message.innerHTML = body.kind === "html" ? body.html : "";
      return;
    }
    st.img.src = body.src;
    st.meta = body.axes;
    st.rendered = true;
    if (isLive(el) && attr(el, "markers") !== "true") st.overlay.innerHTML = "";
    updateStatus(el);
  }

  async function refreshFigure(el) {
    const st = el._py;
    const action = attr(el, "action");
    if (!action || PREVIEW) return;
    if (!connected) {
      st.message.innerHTML = "";
      renderError(st.message, { error: "Python server not connected - start the deck with `pyslides serve`." });
      return;
    }
    el.classList.add("py-busy");
    const seq = (el._pySeq = (el._pySeq || 0) + 1);
    const body = await call(action, {
      args: { ...inputValues(el), ...extraArgs(el) },
      points: st.points,
    }).catch((e) => ({ error: "Request failed: " + e.message }));
    if (seq !== el._pySeq) return;
    el.classList.remove("py-busy");
    if (body.error) {
      renderError(st.message, body);
      return;
    }
    renderFigure(el, body);
  }

  function toData(lim, scale, u) {
    const [a, b] = lim;
    if (scale === "log") {
      const la = Math.log10(a), lb = Math.log10(b);
      return Math.pow(10, la + u * (lb - la));
    }
    return a + u * (b - a);
  }

  /** Convert a mouse event to data coordinates, or null if outside the axes. */
  function eventToData(img, meta, e) {
    const r = img.getBoundingClientRect(); // includes Reveal's CSS scaling
    const fx = (e.clientX - r.left) / r.width;
    const fy = (e.clientY - r.top) / r.height;
    if (fx < meta.left || fx > meta.right || fy < meta.top || fy > meta.bottom) return null;
    const u = (fx - meta.left) / (meta.right - meta.left);
    const v = (meta.bottom - fy) / (meta.bottom - meta.top);
    return { x: toData(meta.xlim, meta.xscale, u), y: toData(meta.ylim, meta.yscale, v), fx, fy };
  }

  async function onFigureClick(el, e) {
    const st = el._py;
    if (PREVIEW || !st.meta || st.points.length >= maxClicks(el)) return;
    if (["symlog", "logit", "function"].includes(st.meta.xscale) || ["symlog", "logit", "function"].includes(st.meta.yscale)) {
      console.warn("[pyslides] only linear and log axes are supported for clicks");
    }
    const p = eventToData(st.img, st.meta, e);
    if (!p) return;
    st.points.push([p.x, p.y]);

    if (attr(el, "markers") !== "false") {
      const dot = document.createElement("div");
      dot.className = "py-marker";
      dot.style.left = p.fx * 100 + "%";
      dot.style.top = p.fy * 100 + "%";
      st.overlay.appendChild(dot);
    }
    updateStatus(el);

    const payload = { args: { ...inputValues(el), ...extraArgs(el) }, points: st.points };
    const onClick = attr(el, "on-click");
    const done = st.points.length >= maxClicks(el);
    const outs = targets(el);
    const resultEls = outs.length ? outs : [st.message];

    if (isLive(el)) refreshFigure(el);
    if (onClick) resultEls.forEach((o) => runInto(o, onClick, payload));
    if (done) {
      const onComplete = attr(el, "on-complete");
      if (onComplete) resultEls.forEach((o) => runInto(o, onComplete, payload));
    }
  }

  // ----------------------------------------------------------- lifecycle
  function onSlideShown(slide) {
    if (!slide || PREVIEW) return;
    slide.querySelectorAll(".py-figure").forEach((el) => {
      if (el._py && !el._py.rendered && !el._py.requested) {
        el._py.requested = connected; // retry after a reconnect if we were offline
        refreshFigure(el);
      }
    });
    slide.querySelectorAll(".py-output").forEach((el) => {
      const on = attr(el, "on");
      if (on === "enter" || (on === "load" && !el._pyLoaded)) {
        el._pyLoaded = true;
        refresh(el);
      }
    });
  }

  function setIndicator(show, state) {
    let dot = document.querySelector(".py-indicator");
    if (!show) return;
    if (!dot) {
      dot = document.createElement("button");
      dot.type = "button";
      dot.className = "py-indicator";
      dot.addEventListener("click", reconnect);
      document.body.appendChild(dot);
    }
    dot.dataset.state = state;
    dot.title = state === "on"
      ? "Python server connected"
      : state === "error"
        ? "Python handlers failed to load - see the terminal (click to retry)"
        : "Python server not connected - run `pyslides serve` (click to retry)";
  }

  let showIndicator = true;
  async function reconnect() {
    const info = await ping();
    connected = !!info;
    document.documentElement.classList.toggle("pyslides-connected", connected);
    document.documentElement.classList.toggle("pyslides-offline", !connected);
    setIndicator(showIndicator, !connected ? "off" : info.load_error ? "error" : "on");
    if (info && info.load_error) console.error("[pyslides]", info.load_error);
    if (deck && deck.isReady && deck.isReady()) onSlideShown(deck.getCurrentSlide());
    return connected;
  }

  async function init(revealDeck) {
    deck = revealDeck;
    const cfg = (deck.getConfig && deck.getConfig().pyslides) || {};
    showIndicator = cfg.indicator !== false && cfg.indicator !== "false";

    const root = deck.getRevealElement ? deck.getRevealElement() : document;
    const any = root.querySelector(".py-button, .py-input, .py-output, .py-figure");
    if (!any) showIndicator = false;

    root.querySelectorAll(".py-input").forEach(setupInput);
    root.querySelectorAll(".py-button").forEach(setupButton);
    root.querySelectorAll(".py-figure").forEach(setupFigure);

    if (PREVIEW) {
      root.querySelectorAll(".py-output, .py-figure-message").forEach((el) => {
        el.innerHTML = "";
        const note = document.createElement("p");
        note.className = "py-preview-note";
        note.textContent = PREVIEW_TEXT;
        el.appendChild(note);
      });
      return; // no ping, no indicator, no actions
    }

    deck.on("slidechanged", (e) => onSlideShown(e.currentSlide));
    await reconnect(); // runs the current slide's actions if the deck is already ready
    if (!(deck.isReady && deck.isReady())) deck.on("ready", (e) => onSlideShown(e.currentSlide));
  }

  // Public API for custom scripts in a deck: PySlides.call("action", {args})
  const api = { call, refresh, runInto, reconnect };

  window.PySlides = function () {
    return { id: "pyslides", init };
  };
  Object.assign(window.PySlides, api);
})();

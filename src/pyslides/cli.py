"""Command line: ``pyslides serve talk.qmd``."""

from __future__ import annotations

import argparse
import re
import secrets
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

from .registry import Registry
from .server import TOKEN_PARAM, WILDCARD_HOSTS, is_loopback, make_server


def _project_output_dir(qmd: Path) -> Path | None:
    """If ``qmd`` is inside a Quarto project with an output-dir, return the html path there."""
    for parent in qmd.parents:
        for name in ("_quarto.yml", "_quarto.yaml"):
            cfg = parent / name
            if cfg.exists():
                m = re.search(r"^\s*output-dir:\s*['\"]?([^'\"\n#]+?)['\"]?\s*(#.*)?$", cfg.read_text(encoding="utf-8"), re.M)
                if m:
                    return parent / m.group(1).strip() / qmd.relative_to(parent).with_suffix(".html")
                return None
    return None


def find_html(qmd: Path) -> Path:
    candidates = [qmd.with_suffix(".html")]
    proj = _project_output_dir(qmd)
    if proj is not None:
        candidates.insert(0, proj)
    for c in candidates:
        if c.exists():
            return c
    raise SystemExit(
        f"Could not find the rendered HTML for {qmd.name} (looked at: "
        + ", ".join(str(c) for c in candidates)
        + "). Pass --html explicitly."
    )


def render(qmd: Path) -> None:
    quarto = shutil.which("quarto")
    if quarto is None:
        raise SystemExit("quarto not found on PATH (use --no-render to serve an existing render).")
    print(f"Rendering {qmd} ...", flush=True)
    result = subprocess.run([quarto, "render", str(qmd)], cwd=qmd.parent)
    if result.returncode != 0:
        raise SystemExit(f"quarto render failed (exit code {result.returncode}).")


def cmd_serve(args: argparse.Namespace) -> None:
    source = Path(args.file).resolve()
    if not source.exists():
        raise SystemExit(f"No such file: {source}")

    token = None
    if not is_loopback(args.host):
        if not args.allow_remote:
            raise SystemExit(
                f"Refusing to serve on {args.host!r}: other machines could run your Python actions.\n"
                "Pass --allow-remote if you really want this (an access token will be required)."
            )
        token = secrets.token_urlsafe(24)

    if source.suffix == ".qmd":
        if not args.no_render:
            render(source)
        html = Path(args.html).resolve() if args.html else find_html(source)
    else:
        html = source

    handlers = Path(args.handlers).resolve() if args.handlers else source.parent / "handlers.py"
    if not handlers.exists():
        if args.handlers:
            raise SystemExit(f"Handlers file not found: {handlers}")
        print(f"Warning: no handlers file at {handlers}; no actions available.", file=sys.stderr)
        registry = Registry(None)
    else:
        registry = Registry(handlers, reload=not args.no_reload)
        try:
            print("Actions:", ", ".join(registry.actions()) or "(none)")
        except Exception as e:  # keep serving; error is shown in the slides too
            print(e, file=sys.stderr)

    root = Path(args.root).resolve() if args.root else html.parent
    server = make_server(root, registry, host=args.host, port=args.port, token=token)
    host, port = server.server_address[:2]
    browse_host = "127.0.0.1" if host in WILDCARD_HOSTS else (f"[{host}]" if ":" in host else host)
    url = f"http://{browse_host}:{port}/{html.relative_to(root).as_posix()}"
    if token:
        url += f"?{TOKEN_PARAM}={token}"
        print(
            "\n*** WARNING: serving on a network address. Anyone who has the link below\n"
            "*** can run your Python actions. Share it only with people you trust.\n",
            file=sys.stderr,
        )
    if not registry.reload:
        print("Handler reloading is off: edits to the handlers file are ignored until restart.")
    print(f"Serving {root}\n  -> {url}\nPress Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="pyslides", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Render (optional) and serve a deck with its Python handlers")
    serve.add_argument("file", help="Presentation .qmd (rendered first) or an already rendered .html")
    serve.add_argument("--handlers", help="Python file with @action functions (default: handlers.py next to the deck)")
    serve.add_argument("--port", type=int, default=8765, help="Port (default 8765; 0 picks a free one)")
    serve.add_argument("--host", default="127.0.0.1", help="Interface to bind (default 127.0.0.1, local only)")
    serve.add_argument(
        "--allow-remote",
        action="store_true",
        help="Allow a non-local --host. Requests then need a random access token, included in the printed URL",
    )
    serve.add_argument(
        "--no-reload",
        action="store_true",
        help="Load the handlers file once and ignore later edits (recommended when presenting)",
    )
    serve.add_argument("--no-render", action="store_true", help="Serve the existing render without running quarto")
    serve.add_argument("--no-browser", action="store_true", help="Do not open a browser")
    serve.add_argument("--html", help="Path to the rendered HTML, if it can't be found automatically")
    serve.add_argument("--root", help="Directory to serve (default: the HTML file's directory)")
    serve.set_defaults(func=cmd_serve)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()

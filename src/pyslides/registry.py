"""Action registry, handler-file loading with hot reload, and argument binding."""

from __future__ import annotations

import importlib.util
import inspect
import os
import sys
import threading
import traceback
import typing
from pathlib import Path
from typing import Any, Callable

# Shared, server-side state that survives slide changes and handler reloads.
state: dict[str, Any] = {}

_ACTIONS: dict[str, Callable[..., Any]] = {}
_RESET_HOOKS: list[Callable[[], Any]] = []


def action(func: Callable[..., Any] | None = None, *, name: str | None = None):
    """Register a function as a callable action.

    Usable as ``@action`` or ``@action(name="other_name")``.
    """

    def register(f: Callable[..., Any]) -> Callable[..., Any]:
        _ACTIONS[name or f.__name__] = f
        return f

    if func is not None:
        return register(func)
    return register


def on_reset(func: Callable[[], Any]) -> Callable[[], Any]:
    """Register a function to run when the presenter resets state."""
    _RESET_HOOKS.append(func)
    return func


class ActionNotFound(KeyError):
    pass


class HandlerLoadError(RuntimeError):
    """The handlers file raised while being imported."""


def _coerce(value: Any, annotation: Any) -> Any:
    """Best-effort conversion of browser-supplied values to annotated types."""
    if annotation is inspect.Parameter.empty or value is None:
        return value
    if isinstance(annotation, str):  # postponed annotations ("int")
        annotation = {"int": int, "float": float, "bool": bool, "str": str}.get(annotation, annotation)
    origin = typing.get_origin(annotation)
    if origin is typing.Union:  # Optional[int] etc.
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            annotation = args[0]
    try:
        if annotation is bool:
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return bool(value)
        if annotation is int:
            return int(float(value))
        if annotation is float:
            return float(value)
        if annotation is str:
            return str(value)
    except (TypeError, ValueError):
        return value
    return value


def bind_arguments(func: Callable[..., Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Pick the keyword arguments ``func`` accepts out of ``payload``."""
    sig = inspect.signature(func)
    accepts_kwargs = any(p.kind is p.VAR_KEYWORD for p in sig.parameters.values())
    kwargs: dict[str, Any] = {}
    for key, value in payload.items():
        param = sig.parameters.get(key)
        if param is not None and param.kind in (param.POSITIONAL_OR_KEYWORD, param.KEYWORD_ONLY):
            kwargs[key] = _coerce(value, param.annotation)
        elif accepts_kwargs:
            kwargs[key] = value
    return kwargs


class Registry:
    """Loads a handlers file and re-imports it whenever it changes on disk.

    With ``reload=False`` the file is loaded once and later edits are ignored,
    so nobody can change the code that runs while you present.
    """

    def __init__(self, handlers_path: str | os.PathLike | None, reload: bool = True):
        self.path = Path(handlers_path).resolve() if handlers_path else None
        self.reload = reload
        self._mtime: float | None = None
        self._lock = threading.Lock()
        self.load_error: str | None = None

    def _maybe_reload(self) -> None:
        if self.path is None:
            return
        if not self.reload and self._mtime is not None:  # loaded once; frozen
            if self.load_error:
                raise HandlerLoadError(self.load_error)
            return
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            raise FileNotFoundError(f"Handlers file not found: {self.path}")
        if mtime == self._mtime:
            if self.load_error:
                raise HandlerLoadError(self.load_error)
            return
        _ACTIONS.clear()
        _RESET_HOOKS.clear()
        module_name = "pyslides_user_handlers"
        spec = importlib.util.spec_from_file_location(module_name, self.path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        # Make sibling modules importable from handlers.py.
        parent = str(self.path.parent)
        if parent not in sys.path:
            sys.path.insert(0, parent)
        self._mtime = mtime  # set first so a broken file isn't re-run every call
        try:
            spec.loader.exec_module(module)
        except BaseException:
            self.load_error = (
                f"Error while loading {self.path.name}:\n" + traceback.format_exc()
            )
            raise HandlerLoadError(self.load_error) from None
        self.load_error = None

    def actions(self) -> list[str]:
        with self._lock:
            self._maybe_reload()
            return sorted(_ACTIONS)

    def get(self, name: str) -> Callable[..., Any]:
        with self._lock:
            self._maybe_reload()
            try:
                return _ACTIONS[name]
            except KeyError:
                raise ActionNotFound(
                    f"No action named {name!r}. Known actions: {', '.join(sorted(_ACTIONS)) or '(none)'}"
                ) from None

    def force_reload(self) -> None:
        with self._lock:
            self._mtime = None
            self._maybe_reload()

    def reset(self) -> None:
        state.clear()
        for hook in list(_RESET_HOOKS):
            hook()

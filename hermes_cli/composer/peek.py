"""Bounded, keyboard-controlled view of the current turn's live reasoning."""

import logging

from prompt_toolkit.application import get_app
from prompt_toolkit.filters import Condition
from prompt_toolkit.layout import Window
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.layout.dimension import Dimension

from hermes_cli.cli_subagent_monitor import modal_prompt_active
from hermes_cli.composer.defaults import CLI_STREAM_PREVIEW_KEYS
from utils.text import sanitize_display_text

logger = logging.getLogger(__name__)


def visible(cli) -> bool:
    return bool(getattr(cli, "_cli_stream_preview_lines", 0) and getattr(cli, "_agent_running", False)
                and getattr(cli, "_cli_stream_preview_open", False))


def _full_height(cli) -> bool:
    return visible(cli) and getattr(cli, "_cli_stream_preview_full", False)


def sync_stream_preview_viewport(cli, app) -> None:
    """Keep the transcript in the primary buffer while the trace fills the viewport."""
    full = _full_height(cli)
    if app.renderer.full_screen != full:
        app.renderer.erase()
        app.renderer.full_screen = full


def preview_rows(cli, *, history: bool = False, width: int | None = None,
                 height: int | None = None) -> list[str]:
    if not visible(cli):
        return []
    from cli import _wrap_panel_text_keep_ws
    text = getattr(cli, "_cli_stream_preview", "")
    text = sanitize_display_text(text).rstrip("\n")
    columns = cli._get_tui_terminal_width() if width is None else width
    rows = _wrap_panel_text_keep_ws(text or "…", columns - 1)
    if history:
        return rows
    limit = cli._cli_stream_preview_lines if height is None else height
    bottom = max(0, len(rows) - limit)
    top = getattr(cli, "_cli_stream_preview_top", None)
    start = bottom if top is None else min(top, bottom)
    return rows[start:start + limit]


def _preview_shortcut(value) -> tuple[str, ...]:
    key = value.strip().lower() if isinstance(value, str) else ""
    modifier, plus, name = key.partition("+")
    if not plus:
        return (key,)
    if modifier == "alt":
        return ("escape", name)
    prefix = {"ctrl": "c-", "shift": "s-"}.get(modifier, modifier + "+")
    return (prefix + name,)


def preview_window(cli, kb):
    def preview_height() -> Dimension:
        rows = get_app().output.get_size().rows if _full_height(cli) else len(preview_rows(cli))
        return Dimension(min=0, preferred=rows, max=rows)

    class PreviewControl(UIControl):
        def create_content(self, width: int, height: int) -> UIContent:
            rows = preview_rows(cli, width=width, height=height)
            return UIContent(get_line=lambda i: [("", rows[i])], line_count=len(rows), show_cursor=False)

    preview = Window(PreviewControl(), height=preview_height, wrap_lines=False, style="class:hint")

    def _can_toggle_preview() -> bool:
        buf = get_app().current_buffer
        return bool(getattr(cli, "_cli_stream_preview_lines", 0) and cli._agent_running
                    and not buf.text and buf.complete_state is None and not getattr(cli, "_attached_images", None)
                    and not modal_prompt_active(cli))

    def _toggle_preview(event):
        cli._cli_stream_preview_open = not getattr(cli, "_cli_stream_preview_open", False)
        cli._cli_stream_preview_top = None
        cli._cli_stream_preview_full = False
        event.app.invalidate()

    preview_open = Condition(lambda: visible(cli) and _can_toggle_preview())

    def _toggle_full_height(event):
        cli._cli_stream_preview_full = not _full_height(cli)
        event.app.invalidate()

    def _scroll_preview(step: int):
        info = preview.render_info
        if not info or not info.window_height:
            return
        history = preview_rows(cli, history=True, width=info.window_width)
        bottom = max(0, len(history) - info.window_height)
        top = getattr(cli, "_cli_stream_preview_top", None)
        current = bottom if top is None else min(top, bottom)
        target = max(0, min(current + step, bottom))
        cli._cli_stream_preview_top = None if target == bottom else target

    configured = getattr(cli, "_cli_stream_preview_keys", None)
    configured = configured if isinstance(configured, dict) else {}
    for name, condition, handler in (
        ("toggle", Condition(_can_toggle_preview), _toggle_preview),
        ("full_height", preview_open, _toggle_full_height),
        ("scroll_up", preview_open, lambda _: _scroll_preview(-1)),
        ("scroll_down", preview_open, lambda _: _scroll_preview(1)),
    ):
        default = CLI_STREAM_PREVIEW_KEYS[name]
        try:
            kb.add(*_preview_shortcut(configured.get(name, default)), filter=condition, eager=True)(handler)
        except ValueError:
            logger.warning("Invalid display.cli_stream_preview_keys.%s, using %s", name, default)
            kb.add(*_preview_shortcut(default), filter=condition, eager=True)(handler)

    return preview

#!/usr/bin/env python3
"""Launch-level smoke test for ticket_viewer.py.

This is intentionally small and blunt: instantiate the Tk app, refresh data,
toggle every view, and assert each view actually renders widgets/canvas items.
It catches the class of failures that py_compile and --help cannot see.
"""
from __future__ import annotations

import argparse
import faulthandler
import importlib.util
import sys
import tkinter as tk
from types import SimpleNamespace
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
VIEWER_PATH = REPO_ROOT / "quadtree-terrain" / "tickets" / "ticket_viewer.py"
DEFAULT_DB = REPO_ROOT / "quadtree-terrain" / "tickets" / ".tickets.db"


def load_viewer_module():
    spec = importlib.util.spec_from_file_location("ticket_viewer", VIEWER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not import {VIEWER_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pump(root: tk.Tk) -> None:
    root.update_idletasks()
    root.update()


def mark(text: str) -> None:
    print(f"[ticket_viewer_smoke] {text}", flush=True)


def main() -> int:
    faulthandler.enable(all_threads=True)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()

    mark("import viewer")
    viewer = load_viewer_module()
    original_build_ui = viewer.TicketViewer._build_ui
    original_refresh = viewer.TicketViewer.refresh

    def marked_build_ui(self):
        mark("enter _build_ui")
        result = original_build_ui(self)
        mark("exit _build_ui")
        return result

    def marked_refresh(self):
        mark("enter refresh")
        result = original_refresh(self)
        mark("exit refresh")
        return result

    viewer.TicketViewer._build_ui = marked_build_ui
    viewer.TicketViewer.refresh = marked_refresh

    mark("create Tk root")
    root = tk.Tk()
    failures = []

    def report_callback_exception(exc, value, tb):
        failures.append((exc, value, tb))
        raise value

    root.report_callback_exception = report_callback_exception  # type: ignore[method-assign]

    try:
        mark("construct TicketViewer")
        app = viewer.TicketViewer(root, args.db)
        mark("pump list view")
        pump(root)
        if not app.tickets:
            raise AssertionError("viewer loaded zero tickets")
        if not app.tree.get_children():
            raise AssertionError("list view rendered zero rows")

        mark("scroll list by mouse wheel")
        before_scroll = app.tree.yview()
        if hasattr(app.tree, "_on_mousewheel"):
            app.tree._on_mousewheel(SimpleNamespace(num=5, delta=0))
        else:
            app.tree.event_generate("<Button-5>")
        pump(root)
        after_scroll = app.tree.yview()
        if after_scroll[0] <= before_scroll[0]:
            raise AssertionError(
                f"mouse wheel did not scroll list: before={before_scroll} after={after_scroll}"
            )

        mark("sort list by header")
        # Header x inside the priority column: id + type + a small inset.
        priority_x = (
            viewer.COLUMN_WIDTHS["id"] + viewer.COLUMN_WIDTHS["type"] + 8
        )
        if hasattr(app.tree, "_on_button_1"):
            app.tree._on_button_1(SimpleNamespace(x=priority_x, y=5))
        else:
            app.sort_by("priority")
        pump(root)
        if not app.tree.get_children():
            raise AssertionError("list sort rendered zero rows")

        mark("render board view")
        app.board_mode_on.set(True)
        app._on_view_mode_toggle()
        pump(root)
        if not app.board_inner.winfo_children():
            raise AssertionError("board view rendered zero columns")

        mark("render gantt view")
        app.gantt_mode_on.set(True)
        app._on_gantt_mode_toggle()
        pump(root)
        if not app.gantt_canvas.find_all():
            raise AssertionError("gantt view rendered zero canvas items")

        mark("return to list view")
        app.gantt_mode_on.set(False)
        app.board_mode_on.set(False)
        app._show_selected_view()
        app._render_current_view()
        pump(root)

        if failures:
            exc, value, _tb = failures[0]
            raise AssertionError(f"Tk callback failed: {exc.__name__}: {value}")

        print(
            "ticket_viewer smoke ok: "
            f"tickets={len(app.tickets)} "
            f"list_rows={len(app.tree.get_children())} "
            f"board_columns={len(app.board_inner.winfo_children())} "
            f"gantt_items={len(app.gantt_canvas.find_all())}"
        )
        return 0
    finally:
        root.destroy()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except tk.TclError as exc:
        print(f"ticket_viewer smoke blocked: Tk display unavailable: {exc}", file=sys.stderr)
        raise SystemExit(2)

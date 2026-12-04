# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Clickable filter chips, shared by the top toolbar and the sidebar.

The strings and markers built here are the ones the smoke tests click, so a
chip keeps the same marker wherever it is shown.  ``make_chip`` is the one
place that knows the filled / outlined look of a chip.
"""

from nicegui import ui

from logview.core import colors
from logview.ui import filter_logic


def make_chip(text, off, color, marker, click, tip=None, icon=None, usable=True):
    """One clickable chip.  Filled = shown (white text on a dark colour,
    dark text on the light ones); outlined = switched off (coloured text on
    the page background, so it stays readable)."""
    text_color = filter_logic.chip_text_color(color)
    props = f"dense clickable color={color}"

    if off:
        props += " outline text-color=grey-7"
    else:
        props += f" text-color={text_color}"

    chip = ui.chip(text, icon=icon, on_click=click).props(props)
    chip.mark(marker)

    if not usable:
        chip.props("disable")
        tip = (
            "This name has * or ? in it, which a filter reads as wildcards - "
            "it cannot be switched here."
        )

    if tip:
        chip.tooltip(tip)

    return chip


def render_level_chips(row, groups, chips, on_toggle):
    """Draw the level chips (a group that is switched off or named by "show
    only" always keeps its chip) and hide the row when there is nothing."""
    row.clear()
    shown = filter_logic.chip_entries(groups, chips)

    with row:
        ui.label("Levels").classes("text-xs text-gray-600")

        for key, name, count in shown:
            make_chip(
                f"{filter_logic.level_label(name)}  {count:,}",
                off=not chips.is_on(key),
                color=filter_logic.level_color(key),
                marker=f"level-chip-{filter_logic.marker_name(key)}",
                click=lambda value=key: on_toggle(value),
                usable=not filter_logic.has_wildcard(key),
            )

        more = len({k for k, _, _ in groups} - {entry[0] for entry in shown})

        if more > 0:
            ui.label(f"+{more} more levels").classes("text-xs text-gray-500")

    row.set_visibility(bool(shown))


def _is_pulsing(pulsing, source):
    """Interpret the optional ``pulsing`` argument of ``render_file_chips``
    (a callable, a collection of sources, or a plain bool)."""
    if not pulsing:
        return False

    if callable(pulsing):
        try:
            return bool(pulsing(source))
        except Exception:
            return False

    if isinstance(pulsing, dict):
        return bool(pulsing.get(source))

    if isinstance(pulsing, (set, frozenset, list, tuple)):
        return source in pulsing

    return bool(pulsing)


def _offset_label(labels, source):
    """Interpret the optional ``offset_labels`` argument (a callable or a
    ``{source: text}`` dict); "" when the file has no offset."""
    if not labels:
        return ""

    if callable(labels):
        try:
            return str(labels(source) or "")
        except Exception:
            return ""

    if isinstance(labels, dict):
        return str(labels.get(source) or "")

    if isinstance(labels, str):
        return labels

    return ""


def render_file_chips(
    row,
    groups,
    chips,
    on_toggle,
    file_colors=None,
    on_color=None,
    pulsing=False,
    offset_labels=None,
    on_offset_click=None,
    offset_label=None,
):
    """Draw the file chips for the "Open Files" panel of the sidebar.

    Each chip gets a small deterministic colour dot; clicking the dot cycles
    that file's colour (``on_color(source)``) without changing the filter.
    ``pulsing`` (a callable, a collection of sources or a bool) adds a subtle
    green dot when that file received tail rows in the last 30 seconds.
    ``offset_labels`` (a callable or ``{source: "+1h"}``, with ``offset_label``
    as a single-text alias) shows the clock offset badge of a file;
    ``on_offset_click(source)`` opens the offset dialog (a small clock icon
    when no offset is active).
    """
    row.clear()
    shown = filter_logic.chip_entries(groups, chips)
    labels = filter_logic.file_labels([source for _, source, _ in shown])
    labels_by_source = offset_labels if offset_labels is not None else offset_label

    with row:
        if not shown:
            ui.label("No files open.").classes("text-xs text-gray-500")

        for key, source, count in shown:
            label = labels.get(source, source)
            marker = filter_logic.marker_name(label)
            color = colors.file_color(source, file_colors)

            with ui.row().classes("items-center no-wrap gap-0"):
                dot = (
                    ui.element("div")
                    .classes("cursor-pointer rounded-full shrink-0")
                    .style(
                        "width: 10px; height: 10px; margin-right: 4px; "
                        f"background: {color}; border: 1px solid "
                        "rgba(0, 0, 0, 0.25);"
                    )
                    .mark(f"file-color-{marker}")
                )
                dot.tooltip(
                    f"Colour tag of this file ({color}). Click to cycle the colour."
                )

                if on_color is not None:
                    dot.on("click", lambda _event, s=source: on_color(s))

                if _is_pulsing(pulsing, source):
                    (
                        ui.element("div")
                        .classes("rounded-full animate-pulse shrink-0")
                        .style(
                            "width: 8px; height: 8px; margin-right: 4px; "
                            "background: #22c55e;"
                        )
                        .mark(f"file-pulse-{marker}")
                        .tooltip("New data is arriving in this file")
                    )

                make_chip(
                    f"{label}  {count:,}",
                    off=not chips.is_on(key),
                    color="primary",
                    marker=f"file-chip-{marker}",
                    click=lambda value=key: on_toggle(value),
                    tip=source,
                    usable=not filter_logic.has_wildcard(key),
                )

                offset = _offset_label(labels_by_source, source)

                if offset:
                    badge = (
                        ui.badge(offset)
                        .props("dense clickable color=blue-grey-8")
                        .mark(f"file-offset-{marker}")
                    )
                    badge.tooltip(
                        "This file's clock offset is applied. Click to change it."
                    )

                    if on_offset_click is not None:
                        badge.on(
                            "click",
                            lambda _event, s=source: on_offset_click(s),
                        )
                elif on_offset_click is not None:
                    clock = (
                        ui.icon("schedule")
                        .classes("cursor-pointer text-sm lv-muted")
                        .mark(f"file-offset-{marker}")
                    )
                    clock.tooltip("Set a clock offset for this file")

                    clock.on(
                        "click", lambda _event, s=source: on_offset_click(s)
                    )

        more = len({k for k, _, _ in groups} - {entry[0] for entry in shown})

        if more > 0:
            ui.label(
                f"+{more} more files (use the filter box: file=...)"
            ).classes("text-xs text-gray-500")


def render_missing_files(column, missing, on_remove):
    """Draw the Open Files entries whose file is gone from disk (phase #7).

    ``missing`` is a list of stored paths whose cached rows are still shown.
    Each gets a plain name, the badge "Missing on disk (cached)" and a small
    Remove button; ``on_remove(path)`` is called on a click.
    """
    column.clear()
    paths = [str(path) for path in missing]
    labels = filter_logic.file_labels(paths)

    with column:
        for path in paths:
            label = labels.get(path, path)

            with ui.row().classes("w-full items-center no-wrap gap-1"):
                ui.label(label).classes(
                    "text-xs text-gray-800 truncate grow"
                ).tooltip(path)
                (
                    ui.badge("Missing on disk (cached)")
                    .props("color=orange")
                    .mark(f"file-missing-{filter_logic.marker_name(label)}")
                )
                (
                    ui.button(
                        "Remove",
                        on_click=lambda value=path: on_remove(value),
                    )
                    .props("dense flat no-caps color=negative")
                    .mark(f"remove-missing-{filter_logic.marker_name(label)}")
                    .tooltip("Remove this file and its cached rows from the workspace")
                )

    column.set_visibility(bool(paths))


def render_extra_chips(row, extras, on_remove):
    """Draw the ready filter pieces made by right-click choices."""
    row.clear()

    with row:
        ui.label("Also").classes("text-xs text-gray-600")

        for clause in extras:
            shown = clause if len(clause) <= 70 else clause[:67] + "..."
            make_chip(
                shown,
                off=False,
                color="secondary",
                marker="extra-chip",
                click=lambda value=clause: on_remove(value),
                tip="Click to remove this condition",
                icon="close",
            )

    row.set_visibility(bool(extras))

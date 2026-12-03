# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Clickable filter chips, shared by the top toolbar and the sidebar.

The strings and markers built here are the ones the smoke tests click, so a
chip keeps the same marker wherever it is shown.  ``make_chip`` is the one
place that knows the filled / outlined look of a chip.
"""

from nicegui import ui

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


def render_file_chips(row, groups, chips, on_toggle):
    """Draw the file chips for the "Open Files" panel of the sidebar."""
    row.clear()
    shown = filter_logic.chip_entries(groups, chips)
    labels = filter_logic.file_labels([source for _, source, _ in shown])

    with row:
        if not shown:
            ui.label("No files open.").classes("text-xs text-gray-500")

        for key, source, count in shown:
            label = labels.get(source, source)
            make_chip(
                f"{label}  {count:,}",
                off=not chips.is_on(key),
                color="primary",
                marker=f"file-chip-{filter_logic.marker_name(label)}",
                click=lambda value=key: on_toggle(value),
                tip=source,
                usable=not filter_logic.has_wildcard(key),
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

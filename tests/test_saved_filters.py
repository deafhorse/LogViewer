# Copyright (c) 2026 Adrian Erik Karadzehenemovic and logp contributors
# SPDX-License-Identifier: MIT
"""Storage of saved filters and the filter history (no UI)."""

import codecs
import json
import threading

import pytest

from logview.core import paths
from logview.services import saved_filters as sf
from logview.services.saved_filters import (
    NameExistsError,
    SavedFilter,
    SavedFilterError,
    SavedFilterStore,
)


@pytest.fixture
def store(tmp_path):
    return SavedFilterStore(tmp_path / "app")


def test_file_lives_in_the_app_folder(tmp_path):
    store = SavedFilterStore(tmp_path)
    assert store.path == tmp_path / "filters.json"
    assert paths.filters_file(tmp_path) == store.path


def test_missing_file_is_an_empty_state_without_a_notice(store):
    state = store.load()
    assert state.filters == [] and state.history == [] and state.notice == ""
    assert not store.path.exists()  # reading never creates the file


def test_round_trip_and_layout(store):
    store.save("Errors", 'level="ERROR"')
    store.save("Sip", 'message="*sip*" OR file="a.log"')
    store.remember('level="ERROR"')
    again = SavedFilterStore(store.path.parent).load()  # a fresh object reads the disk
    assert again.filters == [
        SavedFilter("Errors", 'level="ERROR"'),
        SavedFilter("Sip", 'message="*sip*" OR file="a.log"'),
    ]
    assert again.history == ['level="ERROR"']
    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert data["version"] == sf.SCHEMA_VERSION
    assert set(data) == {"version", "filters", "history"}


def test_non_ascii_names_and_texts_survive(store):
    store.save("Fehler über 10 — 日本", 'message="*ä*"')
    state = SavedFilterStore(store.path.parent).load()
    assert state.filters[0].name == "Fehler über 10 — 日本"


def test_write_is_atomic_and_leaves_no_temp_files(store, monkeypatch):
    store.save("One", "a")
    before = store.path.read_text(encoding="utf-8")
    calls = []
    real = sf.os.replace

    def spy(src, dst):
        calls.append((src, dst))
        assert src.startswith(str(store.path.parent))  # temp file in the same folder
        assert src != str(store.path)
        return real(src, dst)

    monkeypatch.setattr(sf.os, "replace", spy)
    store.save("Two", "b")
    assert calls and calls[0][1] == store.path
    monkeypatch.undo()

    # a failing replace keeps the old file whole and removes the temp file
    def boom(src, dst):
        raise OSError(13, "denied")

    monkeypatch.setattr(sf.os, "replace", boom)
    kept = store.path.read_text(encoding="utf-8")
    with pytest.raises(SavedFilterError, match="could not be written"):
        store.save("Three", "c")
    monkeypatch.undo()
    assert store.path.read_text(encoding="utf-8") == kept != before
    assert [p.name for p in store.path.parent.iterdir()] == ["filters.json"]


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "",
        "[]",
        '{"version": 1, "filters": "x"}',
        '{"version": 1, "filters": [], "history": 5}',
        "\x00\x01\x02",
    ],
)
def test_damaged_file_is_kept_and_reported(store, content):
    store.path.parent.mkdir(parents=True)
    store.path.write_text(content, encoding="utf-8")
    state = store.load()
    assert state.filters == [] and state.history == []
    assert "filters.json is damaged" in state.notice
    assert "starting with none" in state.notice and "left as it is" in state.notice
    assert store.path.read_text(encoding="utf-8") == content  # untouched by reading


def test_newer_version_is_read_only_and_never_written(store):
    content = '{"version": 99, "filters": [{"name": "x", "text": "y"}], "future": 1}'
    store.path.parent.mkdir(parents=True)
    store.path.write_text(content, encoding="utf-8")
    state = store.load()
    assert state.filters == [] and "newer version" in state.notice and "read-only" in state.notice
    store.remember("history text")  # skipped quietly
    for action in (
        lambda: store.save("a", "b"),
        lambda: store.rename("x", "z"),
        lambda: store.delete("x"),
    ):
        with pytest.raises(SavedFilterError, match="newer version"):
            action()
    assert store.path.read_text(encoding="utf-8") == content
    assert [p.name for p in store.path.parent.iterdir()] == ["filters.json"]


def test_history_never_overwrites_a_damaged_file(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{broken", encoding="utf-8")
    store.remember("typed filter")
    assert store.path.read_text(encoding="utf-8") == "{broken"
    assert [p.name for p in store.path.parent.iterdir()] == ["filters.json"]
    assert "next time you save" in store.load().notice and ".damaged-" in store.load().notice


def test_delete_and_rename_also_replace_a_damaged_file_only_with_a_copy(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{broken", encoding="utf-8")
    store.delete("anything")
    copies = [p for p in store.path.parent.iterdir() if ".damaged-" in p.name]
    assert len(copies) == 1 and copies[0].read_text(encoding="utf-8") == "{broken"


def test_unreadable_file_is_not_replaced(store, monkeypatch):
    store.save("Keep", "a")
    before = store.path.read_text(encoding="utf-8")
    real_open = open

    def refuse(path, *args, **kwargs):
        if str(path) == str(store.path):
            raise OSError(5, "no access")

        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(sf, "open", refuse, raising=False)
    assert "in use by another program" in store.load().notice
    store.remember("h")  # skipped
    with pytest.raises(SavedFilterError, match="try again"):
        store.save("New", "b")
    monkeypatch.undo()
    assert store.path.read_text(encoding="utf-8") == before


def test_file_with_a_byte_order_mark_is_read_and_written_without_one(store):
    store.path.parent.mkdir(parents=True)
    payload = '{"version": 1, "filters": [{"name": "Bom", "text": "a"}], "history": []}'
    store.path.write_bytes(codecs.BOM_UTF8 + payload.encode("utf-8"))
    state = store.load()
    assert state.notice == "" and state.filters == [SavedFilter("Bom", "a")]
    store.save("Two", "b")
    assert not store.path.read_bytes().startswith(codecs.BOM_UTF8)
    assert len(store.load().filters) == 2


def test_unusable_entries_and_unknown_keys_are_written_back_unchanged(store):
    odd = {"name": "z" * 500, "text": "t"}
    dup = {"name": "OK", "text": "dup"}
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        json.dumps({
            "version": 1,
            "filters": [{"name": "ok", "text": "a"}, dup, odd, "string"],
            "history": [],
            "future_key": {"a": [1, 2]},
        }),
        encoding="utf-8",
    )
    state = store.load()
    assert "3 saved filter" in state.notice and "kept in the file but not shown" in state.notice
    store.save("New", "n")
    store.remember("h")
    store.rename("New", "Newer")
    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert data["future_key"] == {"a": [1, 2]}
    assert data["filters"][:2] == [{"name": "ok", "text": "a"}, {"name": "Newer", "text": "n"}]
    assert dup in data["filters"] and odd in data["filters"] and "string" in data["filters"]
    assert data["history"] == ["h"]


def test_remember_does_not_write_when_the_text_is_already_first(store):
    store.remember("same")
    stamp = store.path.stat().st_mtime_ns
    store.remember("same")
    assert store.path.stat().st_mtime_ns == stamp


def test_permission_error_on_write_says_the_file_is_in_use(store, monkeypatch):
    monkeypatch.setattr(sf, "_RETRY_WAIT", 0)

    def denied(src, dst):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(sf.os, "replace", denied)
    with pytest.raises(SavedFilterError, match="in use by another program"):
        store.save("a", "b")


def test_replace_is_retried_when_it_fails_briefly(store, monkeypatch):
    monkeypatch.setattr(sf, "_RETRY_WAIT", 0)
    real = sf.os.replace
    calls = []

    def flaky(src, dst):
        calls.append(1)

        if len(calls) < 3:
            raise PermissionError(13, "busy")

        return real(src, dst)

    monkeypatch.setattr(sf.os, "replace", flaky)
    store.save("a", "b")
    monkeypatch.undo()
    assert len(calls) == 3 and [f.name for f in store.load().filters] == ["a"]


def test_two_store_objects_in_two_threads_lose_nothing(tmp_path):
    first, second = SavedFilterStore(tmp_path), SavedFilterStore(tmp_path)
    errors = []

    def work(store, tag):
        for i in range(60):
            try:
                store.save(f"{tag}{i}", "x")
                store.remember(f"{tag}h{i}")
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

    threads = [
        threading.Thread(target=work, args=(first, "a")),
        threading.Thread(target=work, args=(second, "b")),
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert len(first.load().filters) == 120
    assert first._lock is second._lock


def test_undecodable_file_is_damaged_not_a_crash(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_bytes(b"\xff\xfe\x00bad")
    assert "damaged" in store.load().notice


def test_saving_after_damage_keeps_a_copy_of_the_bad_file(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{broken", encoding="utf-8")
    store.save("Fresh", "a")
    copies = [p for p in store.path.parent.iterdir() if ".damaged-" in p.name]
    assert len(copies) == 1 and copies[0].read_text(encoding="utf-8") == "{broken"
    state = store.load()
    assert state.notice == "" and [f.name for f in state.filters] == ["Fresh"]


def test_entries_that_cannot_be_used_are_skipped_with_a_notice(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        json.dumps({
            "version": 1,
            "filters": [
                {"name": "ok", "text": "a"},
                {"name": "OK", "text": "dup"},
                {"name": "", "text": "x"},
                {"name": "n", "text": 5},
                "string",
                {"name": "z" * 500, "text": "t"},
            ],
            "history": ["h1", "h1", 7, "", "h2"],
        }),
        encoding="utf-8",
    )
    state = store.load()
    assert [f.name for f in state.filters] == ["ok"]
    assert state.history == ["h1", "h2"]
    assert "5 saved filter" in state.notice


def test_names_are_unique_ignoring_case(store):
    store.save("Errors", "a")
    with pytest.raises(NameExistsError):
        store.save("errors", "b")
    with pytest.raises(NameExistsError):
        store.save("  ERRORS ", "b")
    assert store.load().filters == [SavedFilter("Errors", "a")]
    state = store.save("errors", "b", replace=True)  # replace keeps the stored name
    assert state.filters == [SavedFilter("Errors", "b")]


def test_name_and_text_limits(store):
    store.save("n" * sf.MAX_NAME, "t" * sf.MAX_TEXT)  # exactly at the limit is fine
    with pytest.raises(SavedFilterError, match="name is too long"):
        store.save("n" * (sf.MAX_NAME + 1), "t")
    with pytest.raises(SavedFilterError, match="too long to save"):
        store.save("x", "t" * (sf.MAX_TEXT + 1))
    for bad in ("", "   ", None, "a\nb", "a\x00b"):
        with pytest.raises(SavedFilterError):
            store.save(bad, "t")
    for bad in ("", "  ", None, "a\x00b"):
        with pytest.raises(SavedFilterError):
            store.save("ok", bad)
    assert len(store.load().filters) == 1


def test_at_most_200_saved_filters(store):
    for i in range(sf.MAX_FILTERS):
        store.save(f"f{i}", "t")
    with pytest.raises(SavedFilterError, match="200"):
        store.save("one too many", "t")
    store.save("f0", "new text", replace=True)  # changing an existing one is still fine
    assert len(store.load().filters) == sf.MAX_FILTERS


def test_rename_and_delete(store):
    store.save("A", "a")
    store.save("B", "b")
    with pytest.raises(NameExistsError):
        store.rename("A", "b")
    state = store.rename("A", "a")  # only the case changes: allowed
    assert [f.name for f in state.filters] == ["a", "B"]
    state = store.rename("a", "Alpha")
    assert state.filters[0] == SavedFilter("Alpha", "a")
    with pytest.raises(SavedFilterError, match="no longer exists"):
        store.rename("gone", "x")
    assert [f.name for f in store.delete("alpha").filters] == ["B"]
    store.delete("never existed")  # no error


def test_two_instances_do_not_overwrite_each_others_additions(tmp_path):
    first = SavedFilterStore(tmp_path)
    second = SavedFilterStore(tmp_path)  # another tab (own object, same file)
    first.save("From tab 1", "a")
    second.save("From tab 2", "b")  # must reload before changing
    first.remember("h1")
    second.remember("h2")
    state = first.load()
    assert [f.name for f in state.filters] == ["From tab 1", "From tab 2"]
    assert state.history == ["h2", "h1"]
    second.delete("From tab 1")
    first.save("Third", "c")
    assert [f.name for f in second.load().filters] == ["From tab 2", "Third"]


def test_threads_do_not_lose_additions(tmp_path):
    store = SavedFilterStore(tmp_path)
    errors = []

    def work(i):
        try:
            store.save(f"t{i}", "x")
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and len(store.load().filters) == 20


def test_history_is_newest_first_without_duplicates_capped_at_20(store):
    for i in range(25):
        store.remember(f"f{i}")
    history = store.load().history
    assert len(history) == sf.MAX_HISTORY == 20
    assert history[0] == "f24" and history[-1] == "f5"
    state = store.remember("f10")  # again: moves to the front, no second copy
    assert state.history[0] == "f10" and state.history.count("f10") == 1
    assert len(state.history) == 20


def test_history_ignores_empty_and_oversized_texts(store):
    for bad in ("", "   ", None, "x" * (sf.MAX_TEXT + 1), "a\x00"):
        store.remember(bad)
    assert not store.path.exists() or store.load().history == []


def test_named_history_entries_round_trip(store):
    store.remember('level="ERROR"', "Errors")
    store.remember("message=*x*")
    state = SavedFilterStore(store.path.parent).load()
    assert state.history == ["message=*x*", 'level="ERROR"']
    assert state.history_labels == {'level="ERROR"': "Errors"}
    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert data["history"] == [
        "message=*x*",
        {"text": 'level="ERROR"', "label": "Errors"},
    ]


def test_legacy_plain_string_history_still_loads_and_stays_plain(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        json.dumps({
            "version": 1,
            "filters": [],
            "history": ['level="ERROR"', "m1"],
        }),
        encoding="utf-8",
    )
    state = store.load()
    assert state.history == ['level="ERROR"', "m1"]
    assert state.history_labels == {}
    state = store.remember("m2")
    assert state.history == ["m2", 'level="ERROR"', "m1"]
    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert data["history"] == ["m2", 'level="ERROR"', "m1"]


def test_remember_updates_the_label_of_the_newest_use(store):
    store.remember("a", "First")
    store.remember("b", "Other")
    state = store.remember("a", "Second")  # same text: moves up, new label wins
    assert state.history == ["a", "b"]
    assert state.history_labels == {"a": "Second", "b": "Other"}
    state = store.remember("a")  # typed again: the name goes away
    assert state.history == ["a", "b"]
    assert state.history_labels == {"b": "Other"}


def test_history_labels_stay_with_the_capped_entries(store):
    store.remember("old", "Old")
    for i in range(sf.MAX_HISTORY):
        store.remember(f"f{i}", f"Name {i}")
    state = store.load()
    assert len(state.history) == sf.MAX_HISTORY
    assert "old" not in state.history and "old" not in state.history_labels
    assert len(state.history_labels) == sf.MAX_HISTORY
    assert state.history_labels["f19"] == "Name 19"


def test_bad_labels_and_duplicate_history_entries_are_read_cleanly(store):
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        json.dumps({
            "version": 1,
            "filters": [],
            "history": [
                {"text": "a", "label": "A"},
                "a",
                {"text": "b", "label": 5},
                {"text": "c", "label": "x" * (sf.MAX_NAME + 50)},
                {"label": "no text"},
                7,
            ],
        }),
        encoding="utf-8",
    )
    state = store.load()
    assert state.history == ["a", "b", "c"]
    assert state.history_labels["a"] == "A"  # the newest duplicate wins
    assert "b" not in state.history_labels
    assert state.history_labels["c"] == "x" * sf.MAX_NAME


def test_remember_does_not_write_when_text_and_label_are_already_first(store):
    store.remember("same", "Name")
    stamp = store.path.stat().st_mtime_ns
    store.remember("same", "Name")
    assert store.path.stat().st_mtime_ns == stamp


def test_file_contents_are_data_only(store):
    # a text that looks like code or markup is kept as plain text
    store.save("__import__('os').system('x')", '<script>alert(1)</script> OR level="ERROR"')
    state = SavedFilterStore(store.path.parent).load()
    assert state.filters[0].name == "__import__('os').system('x')"
    assert state.filters[0].text.startswith("<script>")

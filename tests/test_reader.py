"""Protects SourceReader: plain, .gz, .bz2, .xz and .zip files, encodings and BOM.

Compressed test files are created on the fly in a temp folder from the plain sample logs.
"""

import bz2
import gzip
import lzma
import zipfile

import pytest

pytestmark = pytest.mark.dual  # run against logp.py and logview

BOM = b"\xef\xbb\xbf"


def sample_bytes(data_dir, name):
    return (data_dir / name).read_bytes()


def read_all(logp, path):
    return list(logp.SourceReader().lines(str(path)))


# ---------------------------------------------------------------------------
# plain and compressed single files
# ---------------------------------------------------------------------------

def test_plain_file_lines_keep_line_endings(logp, tmp_path):
    path = tmp_path / "a.log"
    path.write_bytes(b"one\ntwo\nthree")
    assert read_all(logp, path) == ["one\n", "two\n", "three"]


def test_plain_file_crlf_is_translated_to_lf(logp, tmp_path):
    # text mode with universal newlines: \r\n is delivered as \n
    path = tmp_path / "a.log"
    path.write_bytes(b"one\r\ntwo\r\n")
    assert read_all(logp, path) == ["one\n", "two\n"]


def test_plain_file_matches_sample_content(logp, data_dir):
    lines = read_all(logp, data_dir / "syslog.log")
    assert len(lines) == 10
    assert lines[0].startswith("Dec  2 10:15:03 host1 kamailio[123]: ERROR:")
    assert "".join(lines) == (data_dir / "syslog.log").read_text(encoding="utf-8")


def test_empty_file_gives_no_lines(logp, tmp_path):
    path = tmp_path / "empty.log"
    path.write_bytes(b"")
    assert read_all(logp, path) == []


@pytest.mark.parametrize(
    "suffix, opener",
    [
        (".gz", gzip.open),
        (".bz2", bz2.open),
        (".xz", lzma.open),
    ],
)
def test_compressed_file_gives_same_lines_as_plain(logp, data_dir, tmp_path, suffix, opener):
    raw = sample_bytes(data_dir, "iso_app.log")
    path = tmp_path / ("iso_app.log" + suffix)
    with opener(path, "wb") as handle:
        handle.write(raw)
    assert read_all(logp, path) == read_all(logp, data_dir / "iso_app.log")


@pytest.mark.parametrize(
    "suffix, opener",
    [
        (".GZ", gzip.open),
        (".Bz2", bz2.open),
        (".XZ", lzma.open),
    ],
)
def test_compression_detected_by_extension_case_insensitive(logp, tmp_path, suffix, opener):
    path = tmp_path / ("a.log" + suffix)
    with opener(path, "wb") as handle:
        handle.write(b"hello\n")
    assert read_all(logp, path) == ["hello\n"]


def test_compression_is_detected_by_extension_only(logp, tmp_path):
    # a plain text file named *.gz is NOT detected as plain text: reading fails
    path = tmp_path / "fake.gz"
    path.write_bytes(b"plain text, not gzip\n")
    with pytest.raises(OSError):
        read_all(logp, path)


def test_gzip_file_without_gz_extension_is_read_as_garbage_text(logp, tmp_path):
    path = tmp_path / "noext.log"
    with gzip.open(path, "wb") as handle:
        handle.write(b"hello\n")
    lines = read_all(logp, path)
    assert "hello" not in "".join(lines)


def test_missing_file_raises(logp, tmp_path):
    with pytest.raises(FileNotFoundError):
        read_all(logp, tmp_path / "missing.log")


def test_open_file_returns_text_handle_for_plain(logp, tmp_path):
    path = tmp_path / "a.log"
    path.write_bytes(b"x\n")
    with logp.SourceReader().open_file(path) as handle:
        assert handle.read() == "x\n"


def test_open_file_refuses_zip(logp, tmp_path):
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("a.log", "x\n")
    with pytest.raises(ValueError, match="ZIP archives contain multiple files"):
        logp.SourceReader().open_file(path)


# ---------------------------------------------------------------------------
# encodings and BOM
# ---------------------------------------------------------------------------

def test_invalid_utf8_bytes_are_replaced(logp, tmp_path):
    path = tmp_path / "bad.log"
    path.write_bytes(b"ok \xff\xfe bad\nnext line\n")
    assert read_all(logp, path) == ["ok �� bad\n", "next line\n"]


def test_latin1_text_is_decoded_with_replacement(logp, tmp_path):
    path = tmp_path / "latin.log"
    path.write_bytes("Grüße".encode("latin-1") + b"\n")
    assert read_all(logp, path) == ["Gr��e\n"]


def test_utf8_text_is_decoded(logp, tmp_path):
    path = tmp_path / "utf8.log"
    path.write_bytes("Grüße € ä\n".encode("utf-8"))
    assert read_all(logp, path) == ["Grüße € ä\n"]


def test_bom_is_not_stripped_from_plain_file(logp, is_new, data_dir, tmp_path):
    # logp.py only: BOM not stripped (B8/B10 in HANDOFF.md).  logview: see
    # test_bom_is_stripped_from_plain_file
    if is_new:
        pytest.skip("logview strips the BOM")
    path = tmp_path / "bom.jsonl"
    path.write_bytes(BOM + sample_bytes(data_dir, "app.jsonl"))
    lines = read_all(logp, path)
    assert lines[0].startswith("\ufeff{")


def test_bom_is_stripped_from_plain_file(logp, is_new, data_dir, tmp_path):
    if not is_new:
        pytest.skip("logp.py keeps the BOM")
    path = tmp_path / "bom.jsonl"
    path.write_bytes(BOM + sample_bytes(data_dir, "app.jsonl"))
    lines = read_all(logp, path)
    assert lines[0].startswith("{")
    assert lines[1] == '{"@timestamp": "2026-12-02T10:15:04Z", "severity": "warning", "msg": "slow query from 192.0.2.10"}\n'


def test_bom_is_not_stripped_from_gzip_file(logp, is_new, tmp_path):
    path = tmp_path / "bom.log.gz"
    with gzip.open(path, "wb") as handle:
        handle.write(BOM + b"first\nsecond\n")
    if is_new:
        pytest.skip("logview strips the BOM")
    assert read_all(logp, path) == ["\ufefffirst\n", "second\n"]


def test_bom_is_stripped_from_gzip_file(logp, is_new, tmp_path):
    if not is_new:
        pytest.skip("logp.py keeps the BOM")
    path = tmp_path / "bom.log.gz"
    with gzip.open(path, "wb") as handle:
        handle.write(BOM + b"first\nsecond\n")
    assert read_all(logp, path) == ["first\n", "second\n"]


def test_bom_json_line_is_misparsed_by_auto_parser(logp, is_new, data_dir, tmp_path):
    # BOM + JSON first line -> falls to the text parser: no timestamp, whole line as message
    # logp.py behaviour (B8 in HANDOFF.md); logview strips the BOM (3.5b)
    path = tmp_path / "bom.jsonl"
    path.write_bytes(BOM + sample_bytes(data_dir, "app.jsonl"))
    first = read_all(logp, path)[0]
    if is_new:
        pytest.skip("logview strips the BOM: the line is read as JSON")
    row = logp.AutoParser().parse(first, "s")
    assert row[0] is None
    assert row[1] == "INFO"
    assert row[3] == first.rstrip("\r\n")
    assert row[3].startswith("\ufeff{")


# ---------------------------------------------------------------------------
# zip archives
# ---------------------------------------------------------------------------

def make_zip(path, members):
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members:
            if isinstance(content, str):
                content = content.encode("utf-8")
            archive.writestr(name, content)


def test_zip_reads_only_log_txt_out_json_members(logp, tmp_path):
    path = tmp_path / "bundle.zip"
    make_zip(
        path,
        [
            ("a.log", "A1\nA2\n"),
            ("b.txt", "B1\n"),
            ("c.out", "C1\n"),
            ("d.json", '{"message": "D1"}\n'),
            ("e.csv", "E1\n"),
            ("f.log.gz", "F1\n"),
            ("g.jsonl", "G1\n"),
            ("README", "R1\n"),
            ("sub/h.LOG", "H1\n"),
            ("sub/", ""),
        ],
    )
    assert read_all(logp, path) == [
        "A1\n", "A2\n", "B1\n", "C1\n", '{"message": "D1"}\n', "H1\n",
    ]


def test_zip_members_are_read_in_archive_order(logp, tmp_path):
    path = tmp_path / "order.zip"
    make_zip(path, [("z.log", "Z\n"), ("a.log", "A\n")])
    assert read_all(logp, path) == ["Z\n", "A\n"]


def test_zip_member_without_trailing_newline_is_its_own_last_line(logp, tmp_path):
    path = tmp_path / "nonl.zip"
    make_zip(path, [("a.log", "A1\nA2"), ("b.log", "B1\n")])
    assert read_all(logp, path) == ["A1\n", "A2", "B1\n"]


def test_zip_extension_is_case_insensitive(logp, tmp_path):
    path = tmp_path / "UPPER.ZIP"
    make_zip(path, [("a.log", "A\n")])
    assert read_all(logp, path) == ["A\n"]


def test_zip_with_invalid_bytes_is_decoded_with_replacement(logp, tmp_path):
    path = tmp_path / "bad.zip"
    make_zip(path, [("a.log", b"ok \xff\n")])
    assert read_all(logp, path) == ["ok �\n"]


def test_zip_without_matching_members_gives_no_lines(logp, tmp_path):
    path = tmp_path / "none.zip"
    make_zip(path, [("data.bin", b"\x00\x01"), ("x.csv", "a,b\n")])
    assert read_all(logp, path) == []


def test_zip_of_sample_files_gives_all_lines(logp, data_dir, tmp_path):
    path = tmp_path / "samples.zip"
    make_zip(
        path,
        [
            ("asterisk.log", sample_bytes(data_dir, "asterisk.log")),
            ("syslog.log", sample_bytes(data_dir, "syslog.log")),
        ],
    )
    expected = read_all(logp, data_dir / "asterisk.log") + read_all(logp, data_dir / "syslog.log")
    assert read_all(logp, path) == expected
    assert len(expected) == 27  # 17 asterisk lines (incl. 1 blank) + 10 syslog lines


def test_zip_that_is_not_a_zip_raises(logp, tmp_path):
    path = tmp_path / "fake.zip"
    path.write_bytes(b"this is not a zip file")
    with pytest.raises(zipfile.BadZipFile):
        read_all(logp, path)


def test_zip_member_bom_is_not_stripped(logp, is_new, tmp_path):
    path = tmp_path / "bom.zip"
    make_zip(path, [("a.log", BOM + b"first\n")])
    if is_new:
        pytest.skip("logview strips the BOM")
    assert read_all(logp, path) == ["\ufefffirst\n"]


def test_bom_json_line_is_read_as_json_by_auto_parser(logp, is_new, data_dir, tmp_path):
    if not is_new:
        pytest.skip("logp.py does not strip the BOM")
    path = tmp_path / "bom.jsonl"
    path.write_bytes(BOM + sample_bytes(data_dir, "app.jsonl"))
    first = read_all(logp, path)[0]
    assert not first.startswith("\ufeff")
    assert logp.AutoParser().parse(first, "s")[0] == "2026-12-02 10:15:03.123"


def test_zip_member_bom_is_stripped(logp, is_new, tmp_path):
    if not is_new:
        pytest.skip("logp.py keeps the BOM")
    path = tmp_path / "bom.zip"
    make_zip(path, [("a.log", BOM + b"first\n")])
    assert read_all(logp, path) == ["first\n"]


def test_zip_lines_can_be_called_directly(logp, tmp_path):
    path = tmp_path / "direct.zip"
    make_zip(path, [("a.log", "A\n")])
    assert list(logp.SourceReader().zip_lines(str(path))) == ["A\n"]


def test_lines_accepts_path_objects(logp, tmp_path):
    path = tmp_path / "a.log"
    path.write_bytes(b"x\n")
    assert list(logp.SourceReader().lines(path)) == ["x\n"]

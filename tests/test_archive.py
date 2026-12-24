"""A bundle packed as a ZIP archive (``portable_memory/_archive.py``).

Wherever the SDK takes a bundle folder it takes a ZIP archive of one. These tests zip the
shared fixtures with :mod:`zipfile` — a writer the reader shares no code with — and expect the
answers the folders give. Then they hand the reader archives no honest tool writes, built
field by field, and expect each one refused in so many words, before anything is unpacked.
The Swift suite (``BundleArchiveTests.swift``) pins the same messages.
"""
from __future__ import annotations

import os
import random
import struct
import tempfile
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

import pytest

from portable_memory import (
    BundleExporter,
    BundleImporter,
    BundleValidator,
    InMemoryStore,
    MemArchiveError,
    MemLimits,
)
from portable_memory._archive import open_bundle
from portable_memory.cli import main

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "Conformance" / "fixtures"
SAMPLE = FIXTURES / "sample-1.2.mem"
MINIMAL = FIXTURES / "minimal-1.2.mem"
SIGNED = ROOT / "Conformance" / "vectors" / "signed.mem"
BUNDLES = [FIXTURES / "sample.mem", FIXTURES / "sample-1.1.mem", SAMPLE, MINIMAL, SIGNED]
NO_BUNDLE = "no bundle in archive: manifest.json must be at its top level or in its single top-level folder"


# ── Writing archives ──────────────────────────────────────────────────────────────────────

def files_of(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder`` by its relative path."""
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def zip_bundle(dest: Path, folder: Path, *, top: str = "", method: int = zipfile.ZIP_DEFLATED,
               more: dict[str, bytes] | None = None, comment: bytes = b"") -> Path:
    """Zip a bundle folder the way a tool would: its files at the archive's top level, or
    under the folder ``top``."""
    with zipfile.ZipFile(dest, "w", method) as zf:
        for name, data in files_of(folder).items():
            zf.writestr(top + name, data)
        for name, data in (more or {}).items():
            zf.writestr(name, data)
        zf.comment = comment
    return dest


@dataclass
class Raw:
    """One entry of an archive written by hand: every header field a test may want to lie in."""
    name: str | bytes
    data: bytes = b""
    method: int = 0                     # 0 stored, 8 deflated; anything else is written as it is
    flags: int = 0x0800                 # the name is UTF-8
    external: int = 0o100644 << 16      # a regular file
    size: int | None = None             # the unpacked size the headers declare
    local_name: bytes | None = None     # the name in the entry's own header, when it differs


def raw_zip(entries: list[Raw], *, comment: bytes = b"", count: int | None = None, disk: int = 0,
            zip64: bool = False) -> bytes:
    """A ZIP archive, field by field (PKWARE APPNOTE 4.3)."""
    body, directory = bytearray(), bytearray()
    for e in entries:
        name = e.name if isinstance(e.name, bytes) else e.name.encode("utf-8")
        local = name if e.local_name is None else e.local_name
        packed = e.data
        if e.method == 8:
            deflate = zlib.compressobj(9, zlib.DEFLATED, -15)
            packed = deflate.compress(e.data) + deflate.flush()
        crc = zlib.crc32(e.data)
        size = len(e.data) if e.size is None else e.size
        offset = len(body)
        body += struct.pack("<4s5H3L2H", b"PK\x03\x04", 20, e.flags, e.method, 0, 0x21, crc,
                            len(packed), size, len(local), 0) + local + packed
        if zip64:   # every field that can move to the ZIP64 extra field does
            extra = struct.pack("<2H3Q", 1, 24, size, len(packed), offset)
            packed_field = size_field = offset_field = 0xFFFFFFFF
        else:
            extra, packed_field, size_field, offset_field = b"", len(packed), size, offset
        directory += struct.pack("<4s6H3L5H2L", b"PK\x01\x02", 0x031E, 45 if zip64 else 20, e.flags,
                                 e.method, 0, 0x21, crc, packed_field, size_field, len(name), len(extra),
                                 0, 0, 0, e.external, offset_field) + name + extra
    n = len(entries) if count is None else count
    end = b""
    if zip64:
        end += struct.pack("<4sQ2H2L4Q", b"PK\x06\x06", 44, 0x031E, 45, 0, 0, n, n, len(directory), len(body))
        end += struct.pack("<4sLQL", b"PK\x06\x07", 0, len(body) + len(directory), 1)
        end += struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, len(comment))
    else:
        end += struct.pack("<4s4H2LH", b"PK\x05\x06", disk, disk, n, n, len(directory), len(body), len(comment))
    return bytes(body + directory + end + comment)


def bundle_entries(folder: Path = MINIMAL, top: str = "") -> list[Raw]:
    """A bundle folder as hand-written entries, for a test to add its own to."""
    return [Raw(top + name, data, method=8) for name, data in files_of(folder).items()]


def write(tmp_path: Path, data: bytes, name: str = "bundle.zip") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def refusal(path: Path) -> str:
    """Why the reader refuses ``path``. The test fails if it does not."""
    with pytest.raises(MemArchiveError) as caught:
        with open_bundle(path):
            pass
    return str(caught.value)


@pytest.fixture
def scratch(monkeypatch) -> list[str]:
    """Every temporary folder the SDK makes during the test."""
    made: list[str] = []
    mkdtemp = tempfile.mkdtemp

    def recording(*args, **kwargs):
        made.append(mkdtemp(*args, **kwargs))
        return made[-1]

    monkeypatch.setattr(tempfile, "mkdtemp", recording)
    return made


# ── An archive of a bundle reads like the bundle ──────────────────────────────────────────

@pytest.mark.parametrize("method", [zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED], ids=["deflated", "stored"])
@pytest.mark.parametrize("top", ["", "my-memory.mem/"], ids=["at-top-level", "in-one-folder"])
@pytest.mark.parametrize("folder", BUNDLES, ids=lambda p: p.name)
def test_zipped_fixture_validates_like_its_folder(tmp_path, scratch, folder, top, method):
    archive = zip_bundle(tmp_path / "bundle.zip", folder, top=top, method=method)
    from_folder = BundleValidator().validate(folder)
    from_archive = BundleValidator().validate(archive)
    assert from_folder.ok and from_archive.ok, from_archive.issues
    assert from_archive.manifest == from_folder.manifest
    # Unpacked once, into a folder that is gone when the call returns.
    assert len(scratch) == 1 and not os.path.exists(scratch[0])


def test_an_archive_unpacks_to_the_bundle_s_own_files(tmp_path):
    archive = zip_bundle(tmp_path / "bundle.zip", SAMPLE, top="sample-1.2.mem/")
    with open_bundle(archive) as folder:
        assert files_of(Path(folder)) == files_of(SAMPLE)
        assert os.name != "posix" or os.stat(folder).st_mode & 0o077 == 0     # private to this user
    with open_bundle(SAMPLE) as folder:                 # a folder is handed back as it is
        assert folder == os.fspath(SAMPLE)


def test_a_path_that_does_not_exist_is_still_a_missing_manifest(tmp_path):
    assert BundleValidator().validate(tmp_path / "nowhere.zip").issues == ["manifest.json missing"]


def test_signature_is_checked_through_an_archive(tmp_path):
    import json

    from portable_memory import PortableSigningKey, PortableVerifyingKey

    key = json.loads((SIGNED.parent / "signing-test-key.json").read_text(encoding="utf-8"))
    trusted = PortableVerifyingKey(raw_representation=bytes.fromhex(key["publicKeyHex"]))
    archive = zip_bundle(tmp_path / "signed.zip", SIGNED, top="signed.mem/")
    assert BundleValidator().validate(archive, trusted_keys=[trusted]).ok
    wrong = BundleValidator().validate(archive, trusted_keys=[PortableSigningKey().verifying_key])
    assert wrong.issues == ["manifest signature invalid or not signed by a trusted key"]


def test_import_from_an_archive_is_the_import_from_its_folder(tmp_path):
    archive = zip_bundle(tmp_path / "bundle.zip", SAMPLE, top="sample-1.2.mem/")
    from_folder, from_archive = InMemoryStore(generator="test/1"), InMemoryStore(generator="test/1")
    report = BundleImporter().import_bundle(from_folder, SAMPLE)
    assert BundleImporter().import_bundle(from_archive, archive) == report
    assert report.applied["episode"] == 11

    def streams(store: InMemoryStore, out: Path) -> dict[str, bytes]:
        BundleExporter().export(store, out)
        return {name: data for name, data in files_of(out).items() if name != "manifest.json"}

    assert streams(from_archive, tmp_path / "a.mem") == streams(from_folder, tmp_path / "f.mem")


def test_what_tools_put_in_an_archive_besides_the_bundle(tmp_path):
    # macOS: a __MACOSX folder beside the content, and .DS_Store.
    mac = zip_bundle(tmp_path / "mac.zip", SAMPLE, top="my.mem/", more={
        "__MACOSX/._my.mem": b"\x00\x05\x16\x07", "__MACOSX/my.mem/._manifest.json": b"\x00\x05\x16\x07",
        ".DS_Store": b"Bud1"})
    assert BundleValidator().validate(mac).ok
    flat = zip_bundle(tmp_path / "flat.zip", SAMPLE, more={"__MACOSX/._manifest.json": b"\x00\x05\x16\x07"})
    with open_bundle(flat) as folder:
        assert not os.path.exists(os.path.join(folder, "__MACOSX"))
    # Files of the exporter's own beside the manifest — as in a folder, they are not the validator's business.
    more = zip_bundle(tmp_path / "more.zip", SAMPLE, more={"README.txt": b"hello", "memories.json": b"[]"})
    assert BundleValidator().validate(more).ok
    # Entries for the folders themselves, as `zip -r` writes them.
    folders = [Raw("my.mem/"), Raw("my.mem/items/"), Raw("my.mem/audit/"), *bundle_entries(MINIMAL, "my.mem/")]
    assert BundleValidator().validate(write(tmp_path, raw_zip(folders), "folders.zip")).ok
    # A comment after the end record — even one that holds the bytes of an end record: the
    # real one is the one whose comment runs to the end of the file.
    comment = struct.pack("<4s4H2LH", b"PK\x05\x06", 0, 0, 0, 0, 0, 0, 0) + b" exported for you"
    assert BundleValidator().validate(zip_bundle(tmp_path / "c.zip", SAMPLE, comment=comment)).ok


def test_an_archive_written_to_a_stream(tmp_path):
    """Written to a pipe, an entry's sizes come after its data; the directory still has them."""

    class Pipe:
        def __init__(self) -> None:
            self.data = bytearray()

        def write(self, block) -> int:
            self.data += block
            return len(block)

        def flush(self) -> None:
            pass

    pipe = Pipe()
    with zipfile.ZipFile(pipe, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files_of(SAMPLE).items():
            zf.writestr(name, data)
    assert struct.unpack_from("<H", pipe.data, 6)[0] & 0x0008     # "sizes follow the data"
    assert BundleValidator().validate(write(tmp_path, bytes(pipe.data))).ok


def test_zip64_archive(tmp_path, monkeypatch):
    by_hand = write(tmp_path, raw_zip(bundle_entries(SAMPLE, "my.mem/"), zip64=True), "by-hand.zip")
    assert BundleValidator().validate(by_hand).ok
    # And as zipfile writes it, told that 16 bytes or two entries are already too many for the
    # classic records.
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 16)
    monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 1)
    archive = zip_bundle(tmp_path / "zip64.zip", SAMPLE)
    monkeypatch.undo()
    data = archive.read_bytes()
    if b"PK\x06\x06" not in data or b"PK\x06\x07" not in data:
        pytest.skip("this zipfile wrote no ZIP64 records")
    assert BundleValidator().validate(archive).ok


# ── Paths ─────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name, shown", [
    ("../evil.txt", "../evil.txt"),
    ("items/../../evil.txt", "items/../../evil.txt"),
    ("/tmp/evil.txt", "/tmp/evil.txt"),
    ("C:/evil.txt", "C:/evil.txt"),
    ("items\\..\\evil.txt", "items\\..\\evil.txt"),
    ("./evil.txt", "./evil.txt"),
    ("items//evil.txt", "items//evil.txt"),
    ("~/evil.txt", "~/evil.txt"),
    ("items/evil\n\x1b[2J.txt", "items/evil??[2J.txt"),
    # A slash and the accent after it: one character to some string types, a slash and a
    # name to the file system.
    ("../\u0301evil.txt", "../\u0301evil.txt"),
    ("..", ".."),
    ("", ""),
])
def test_a_path_that_could_leave_the_folder_is_refused(tmp_path, scratch, name, shown):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    archive = write(inbox, raw_zip([*bundle_entries(), Raw(name, b"gotcha")]))
    assert refusal(archive) == f"unsafe path in archive: {shown}"
    assert scratch == []                                    # refused on its directory: nothing unpacked
    assert sorted(p.name for p in tmp_path.rglob("*")) == ["bundle.zip", "inbox"]


def test_a_traversal_archive_from_zipfile_is_refused_everywhere(tmp_path, capsys):
    archive = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for name, data in files_of(MINIMAL).items():
            zf.writestr(name, data)
        zf.writestr("../evil.txt", b"gotcha")
    message = "unsafe path in archive: ../evil.txt"

    result = BundleValidator().validate(archive)
    assert not result.ok and result.manifest is None and result.issues == [message]

    store = InMemoryStore()
    with pytest.raises(MemArchiveError) as caught:
        BundleImporter().import_bundle(store, archive)
    assert str(caught.value) == message and isinstance(caught.value, ValueError)
    assert not store.episodes and not store.tombstones and not store.passthrough

    assert main(["validate", str(archive)]) == 1
    assert f"  - {message}\n" in capsys.readouterr().err
    assert main(["render", str(archive)]) == 2
    assert capsys.readouterr().err == f"error: {message}\n"
    assert not (tmp_path.parent / "evil.txt").exists()


def test_other_things_a_path_may_not_be(tmp_path, scratch):
    link = Raw("latest", b"items/episode.jsonl", external=0o120777 << 16)
    assert refusal(write(tmp_path, raw_zip([*bundle_entries(), link]))) == "symbolic link in archive: latest"
    again = Raw("manifest.json", b"{}")
    assert refusal(write(tmp_path, raw_zip([*bundle_entries(), again]))) == "duplicate path in archive: manifest.json"
    as_folder = Raw("manifest.json/")
    assert refusal(write(tmp_path, raw_zip([*bundle_entries(), as_folder]))) == "duplicate path in archive: manifest.json/"
    not_utf8 = Raw(b"items/\xff\xfe.jsonl", b"{}")
    assert refusal(write(tmp_path, raw_zip([*bundle_entries(), not_utf8]))) == "archive entry name is not UTF-8"
    long = Raw("items/" + "a" * 1019, b"{}")
    assert refusal(write(tmp_path, raw_zip([*bundle_entries(), long]))) == "path too long in archive (limit 1024 bytes)"
    assert scratch == []
    # A file where the bundle needs a folder is found while unpacking.
    file_for_folder = Raw("items", b"not a folder")
    assert refusal(write(tmp_path, raw_zip([*bundle_entries(), file_for_folder]))) == "duplicate path in archive: items"
    assert len(scratch) == 1 and not os.path.exists(scratch[0])


def test_a_name_may_start_with_a_combining_character(tmp_path):
    """Unusual, but a name like any other to a file system — and so to both SDKs."""
    for name in ("\u0301x.txt", "notes/\u0301x.txt", "\u200dx.txt"):
        assert BundleValidator().validate(write(tmp_path, raw_zip([*bundle_entries(), Raw(name, b"x")]))).ok
    inside = [*bundle_entries(MINIMAL, "my.mem/"), Raw("my.mem/\u0301x.txt", b"x")]
    assert BundleValidator().validate(write(tmp_path, raw_zip(inside))).ok


def test_an_entry_wrong_in_two_ways_is_named_for_the_first_one_met(tmp_path, scratch):
    """An entry's own header is read, then its file is made, then its bytes are read — in both
    SDKs, so both describe an entry that is wrong twice over in the same words."""
    in_the_way = [Raw("x/y.txt", b"1"), Raw("x", b"2", local_name=b"z")]
    assert refusal(write(tmp_path, raw_zip([*bundle_entries(), *in_the_way]))) == \
        "damaged ZIP archive: entry does not match the directory: x"
    name = "items/" + "n" * 300                         # no file system takes a name this long
    lying = Raw(name, bytes(100), method=8, size=1)
    assert refusal(write(tmp_path, raw_zip([*bundle_entries(), lying]))) == f"cannot unpack archive entry: {name}"
    assert len(scratch) == 2 and not any(os.path.exists(folder) for folder in scratch)


def test_a_deeply_nested_archive_is_removed_all_the_same(tmp_path, scratch):
    """Folders inside folders, more of them than the process may have files open: the
    temporary folder still goes."""
    resource = pytest.importorskip("resource")
    archive = write(tmp_path, raw_zip([*bundle_entries(), Raw("d/" * 200 + "f.txt", b"x")]))
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    in_use = len(os.listdir("/dev/fd")) if os.path.isdir("/dev/fd") else 32
    resource.setrlimit(resource.RLIMIT_NOFILE, (in_use + 32, hard))
    try:
        assert BundleValidator().validate(archive).ok
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
    assert len(scratch) == 1 and not os.path.exists(scratch[0])


# ── Limits ────────────────────────────────────────────────────────────────────────────────

def test_an_entry_over_the_file_limit_is_refused(tmp_path, monkeypatch, scratch):
    entries = bundle_entries()
    limit = max(len(e.data) for e in entries)
    monkeypatch.setattr(MemLimits, "max_file_bytes", limit)
    assert BundleValidator().validate(write(tmp_path, raw_zip(entries))).ok       # at the limit
    message = f"archive entry exceeds size limit: embeddings/big.vec (limit {limit} bytes)"
    scratch.clear()
    big = Raw("embeddings/big.vec", bytes(limit + 1), method=8)                    # a few bytes, packed
    assert refusal(write(tmp_path, raw_zip([*entries, big]))) == message
    # The packed size counts as well: it is what the reader would have to read.
    noise = random.Random(7).randbytes(limit + 1)
    packed = Raw("embeddings/big.vec", noise, size=1)
    assert refusal(write(tmp_path, raw_zip([*entries, packed]))) == message
    assert BundleValidator().validate(write(tmp_path, raw_zip([*entries, big]))).issues == [message]
    assert scratch == []


def test_an_entry_that_unpacks_to_more_than_it_declares_is_stopped(tmp_path, scratch):
    """The size in a header is a claim; the limits were checked against it, so it is enforced."""
    bomb = Raw("items/zeros.jsonl", bytes(4 * 1024 * 1024), method=8, size=64)
    assert refusal(write(tmp_path, raw_zip([*bundle_entries(), bomb]))) == \
        "archive entry is larger than it declares: items/zeros.jsonl"
    assert len(scratch) == 1 and not os.path.exists(scratch[0])   # what was unpacked is gone
    short = Raw("items/zeros.jsonl", bytes(64), method=8, size=4096)
    assert refusal(write(tmp_path, raw_zip([*bundle_entries(), short]))) == \
        "damaged ZIP archive: entry is shorter than it declares: items/zeros.jsonl"
    stored = Raw("items/zeros.jsonl", bytes(64), size=4096)
    assert refusal(write(tmp_path, raw_zip([*bundle_entries(), stored]))) == \
        "damaged ZIP archive: stored entry declares two sizes: items/zeros.jsonl"


def test_too_many_entries_are_refused(tmp_path, monkeypatch, scratch):
    many = [Raw("manifest.json", b"{}"), *(Raw(f"items/kind{i}.jsonl") for i in range(MemLimits.max_archive_entries))]
    assert refusal(write(tmp_path, raw_zip(many))) == "too many entries in archive (limit 10000)"

    entries = bundle_entries()
    monkeypatch.setattr(MemLimits, "max_archive_entries", len(entries))
    assert BundleValidator().validate(write(tmp_path, raw_zip(entries))).ok       # at the limit
    scratch.clear()
    message = f"too many entries in archive (limit {len(entries)})"
    one_more = [*entries, Raw("items/one-more.jsonl")]
    assert refusal(write(tmp_path, raw_zip(one_more))) == message
    # The count in the end record is a claim as well: the directory itself is walked.
    assert refusal(write(tmp_path, raw_zip(one_more, count=1))) == message
    assert BundleValidator().validate(write(tmp_path, raw_zip(one_more))).issues == [message]
    assert scratch == []
    assert refusal(write(tmp_path, raw_zip(entries, count=1))) == \
        "damaged ZIP archive: its directory does not match its end record"


def test_an_archive_over_the_total_limit_is_refused(tmp_path, monkeypatch, scratch):
    entries = bundle_entries()
    total = sum(len(e.data) for e in entries)
    monkeypatch.setattr(MemLimits, "max_archive_bytes", total)
    assert BundleValidator().validate(write(tmp_path, raw_zip(entries))).ok       # at the limit
    scratch.clear()
    message = f"archive exceeds size limit (limit {total} bytes)"
    assert refusal(write(tmp_path, raw_zip([*entries, Raw("items/one-more.jsonl", b"{", method=8)]))) == message
    # Packed bytes add up too: a thousand entries that unpack to nothing are still a thousand to read.
    hollow = [Raw(f"items/kind{i}.jsonl", bytes(total // 500), size=0) for i in range(1000)]
    assert refusal(write(tmp_path, raw_zip([*entries, *hollow]))) == message
    assert scratch == []


def test_a_limit_below_zero_is_a_limit_of_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(MemLimits, "max_archive_entries", -1)
    assert refusal(write(tmp_path, raw_zip([]))) == NO_BUNDLE
    assert refusal(write(tmp_path, raw_zip(bundle_entries()))) == "too many entries in archive (limit 0)"
    monkeypatch.undo()
    monkeypatch.setattr(MemLimits, "max_file_bytes", -1)
    assert refusal(write(tmp_path, raw_zip(bundle_entries()))) == \
        "archive entry exceeds size limit: CHECKSUMS (limit 0 bytes)"
    monkeypatch.undo()
    monkeypatch.setattr(MemLimits, "max_archive_bytes", -1)
    assert refusal(write(tmp_path, raw_zip(bundle_entries()))) == "archive exceeds size limit (limit 0 bytes)"


# ── Not an archive of a bundle ────────────────────────────────────────────────────────────

def test_a_file_that_is_no_archive(tmp_path):
    not_a_zip = "not a bundle: the path is a file, and it is not a ZIP archive"
    assert refusal(write(tmp_path, b"[2026-01-01] - a note\n", "export.txt")) == not_a_zip
    assert refusal(write(tmp_path, b"", "empty.zip")) == not_a_zip
    assert BundleValidator().validate(tmp_path / "export.txt").issues == [not_a_zip]
    whole = raw_zip(bundle_entries())
    assert refusal(write(tmp_path, whole[: len(whole) // 2])) == "damaged ZIP archive: no end record (is the file complete?)"


def test_an_archive_without_a_bundle_in_the_expected_place(tmp_path):
    two_folders = [*bundle_entries(MINIMAL, "a.mem/"), *bundle_entries(MINIMAL, "b.mem/")]
    beside_a_file = [*bundle_entries(MINIMAL, "a.mem/"), Raw("notes.txt", b"hello")]
    too_deep = bundle_entries(MINIMAL, "exports/a.mem/")
    no_manifest = [e for e in bundle_entries(MINIMAL, "a.mem/") if e.name != "a.mem/manifest.json"]
    for entries in (two_folders, beside_a_file, too_deep, no_manifest, []):
        assert refusal(write(tmp_path, raw_zip(entries))) == NO_BUNDLE


def test_what_this_reader_does_not_read(tmp_path):
    def with_entry(entry: Raw) -> Path:
        return write(tmp_path, raw_zip([*bundle_entries(), entry]))

    assert refusal(with_entry(Raw("items/secret.jsonl", b"\x00" * 24, flags=0x0801))) == \
        "unsupported ZIP archive: encrypted entry: items/secret.jsonl"
    assert refusal(with_entry(Raw("items/packed.jsonl", b"BZh9", method=12))) == \
        "unsupported ZIP archive: compression method 12: items/packed.jsonl"
    assert refusal(write(tmp_path, raw_zip(bundle_entries(), disk=1))) == \
        "unsupported ZIP archive: it spans several disks"


def test_damage_is_reported_as_damage(tmp_path):
    def damaged(data: bytes) -> str:
        return refusal(write(tmp_path, data))

    stored = raw_zip([Raw(e.name, e.data) for e in bundle_entries()])
    at = stored.index(b'"format"')
    assert damaged(stored[:at] + b"X" + stored[at + 1:]) == "damaged ZIP archive: CRC-32 mismatch: manifest.json"

    garbage = Raw("items/garbage.jsonl", random.Random(3).randbytes(64), method=8)
    whole = bytearray(raw_zip([*bundle_entries(), garbage]))
    start = whole.index(b"items/garbage.jsonl") + len("items/garbage.jsonl")
    whole[start:start + 8] = b"\xff" * 8                          # no deflate block starts like this
    assert damaged(bytes(whole)) == "damaged ZIP archive: compressed data is corrupt: items/garbage.jsonl"

    renamed = Raw("items/a.jsonl", b"{}", local_name=b"items/b.jsonl")
    assert damaged(raw_zip([*bundle_entries(), renamed])) == \
        "damaged ZIP archive: entry does not match the directory: items/a.jsonl"

    # A directory that says an entry starts where the file has already ended.
    whole = bytearray(raw_zip(bundle_entries()))
    at = whole.rindex(b"PK\x01\x02") + 42
    whole[at:at + 4] = struct.pack("<L", len(whole))
    assert damaged(bytes(whole)) == "damaged ZIP archive: a record points outside the file"


def test_no_archive_makes_the_reader_fail_any_other_way(tmp_path):
    """Whatever is done to an archive, the reader unpacks it or refuses it — the importer and
    the CLI rely on :class:`MemArchiveError` being the only way out."""
    rng = random.Random(20261218)
    whole = [raw_zip(bundle_entries(MINIMAL, "m.mem/")), raw_zip(bundle_entries(), zip64=True),
             zip_bundle(tmp_path / "z.zip", MINIMAL).read_bytes()]
    path = tmp_path / "fuzz.zip"
    refused = 0
    for round_ in range(600):
        data = bytearray(whole[round_ % len(whole)])
        kind = rng.randrange(4)
        if kind == 0:                                   # flip a few bytes
            for _ in range(rng.randint(1, 6)):
                data[rng.randrange(len(data))] ^= 1 << rng.randrange(8)
        elif kind == 1:                                 # cut it short
            del data[rng.randrange(len(data)):]
        elif kind == 2:                                 # all ones in a field
            at = rng.randrange(len(data) - 4)
            data[at:at + rng.choice((2, 4))] = b"\xff" * 4
        else:                                           # noise where the records are
            at = rng.randrange(len(data))
            data[at:at + 16] = rng.randbytes(16)
        path.write_bytes(data)
        try:
            with open_bundle(path) as folder:
                BundleValidator().validate(folder)
        except MemArchiveError:
            refused += 1
    assert 300 < refused < 600      # most damage is caught here; the rest is the validator's


# ── Around the reader ─────────────────────────────────────────────────────────────────────

def test_the_temporary_folder_goes_when_the_import_fails(tmp_path, scratch):
    class Down(InMemoryStore):
        def import_episode(self, e, ext):
            raise RuntimeError("store is down")

    archive = zip_bundle(tmp_path / "bundle.zip", SAMPLE)
    with pytest.raises(RuntimeError, match="store is down"):
        BundleImporter().import_bundle(Down(), archive)
    assert len(scratch) == 1 and not os.path.exists(scratch[0])


def test_cli_reads_an_archive_wherever_it_reads_a_bundle(tmp_path, capsys):
    archive = zip_bundle(tmp_path / "my-memory.zip", SAMPLE, top="sample-1.2.mem/")

    def run(*argv: str) -> str:
        assert main(list(argv)) == 0
        return capsys.readouterr().out

    assert run("validate", str(archive)) == f"OK  {archive} — 9 files verified, format 1.2.0\n"
    assert run("inspect", str(archive)).replace(str(archive), "B") == run("inspect", str(SAMPLE)).replace(str(SAMPLE), "B")
    assert run("render", str(archive)) == run("render", str(SAMPLE))
    run("export", "--to", "omp", str(archive), "--out", str(tmp_path / "omp"))
    assert files_of(tmp_path / "omp") == files_of(FIXTURES / "omp" / "sample-1.2")

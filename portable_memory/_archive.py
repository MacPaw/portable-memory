"""A bundle packed as a ZIP archive — unpacked for the readers, within limits.

Spec §1 lets a bundle be "packaged as a single archive" without naming the format; ZIP is what
implementations ship. So wherever the SDK takes a bundle folder, a path that names a *file* is
read as a ZIP archive: :func:`open_bundle` unpacks it into a private temporary folder, hands
that folder to the unchanged readers, and removes it when they are done.

An archive is untrusted input, and what a ZIP header says about an entry is a claim. So this
reader

* walks the archive's directory one entry at a time and stops at
  ``MemLimits.max_archive_entries`` — nothing proportional to a crafted archive is held in
  memory;
* refuses, before it writes anything, an entry above ``MemLimits.max_file_bytes`` and an
  archive above ``MemLimits.max_archive_bytes`` in total, and while unpacking stops at the
  size an entry declares;
* refuses a path that could leave the folder (``..``, absolute, backslash, drive letter), a
  symbolic link, and the same path twice;
* reads what every ZIP tool writes — entries stored or deflated, not encrypted, named in
  UTF-8, ZIP64 included — and says so about anything else.

The container is read here, not with :mod:`zipfile`, for two reasons. ``zipfile`` loads an
archive's whole directory, one object per entry, before the entries can be counted. And this
module is the twin of ``BundleArchive.swift`` in the Swift SDK, which has no ZIP library to
lean on: read the same way, both SDKs accept and refuse the same archives in the same words.
Decompression itself is :mod:`zlib`.
"""
from __future__ import annotations

import os
import struct
import tempfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from typing import BinaryIO, Iterator

from .format import BundlePath, MemLimits

# Record signatures (PKWARE APPNOTE 4.3).
_LOCAL = b"PK\x03\x04"
_CENTRAL = b"PK\x01\x02"
_END = b"PK\x05\x06"
_END64 = b"PK\x06\x06"
_END64_LOCATOR = b"PK\x06\x07"

_STORED, _DEFLATED = 0, 8
#: General-purpose flag bits that mean an entry cannot be read without a key: traditional
#: encryption, strong encryption, masked header values.
_ENCRYPTED = 0x0001 | 0x0040 | 0x2000
_CHUNK = 64 * 1024
#: Longest entry path, in bytes. No file system takes more in one path, and together with the
#: entry limit it bounds what the directory of a crafted archive can make this reader hold.
_MAX_PATH_BYTES = 1024
#: The folder macOS adds beside the content of an archive, and the file Finder leaves around.
_MACOS_FOLDER, _MACOS_FILE = "__MACOSX", ".DS_Store"


class MemArchiveError(ValueError):
    """A ZIP archive that is not a readable, safe copy of a bundle. The message says why."""


def _damaged(detail: str) -> MemArchiveError:
    return MemArchiveError(f"damaged ZIP archive: {detail}")


def _unsupported(detail: str) -> MemArchiveError:
    return MemArchiveError(f"unsupported ZIP archive: {detail}")


def _shown(name: str) -> str:
    """An entry name fit to print: an archive may put control characters in one."""
    return "".join("?" if ord(c) < 0x20 or ord(c) == 0x7F else c for c in name)


@dataclass(frozen=True)
class _Entry:
    """One line of the archive's directory."""
    name: str        # as the archive spells it; a folder's ends with "/"
    raw_name: bytes
    method: int
    crc: int
    packed: int      # bytes the entry takes in the archive
    size: int        # bytes it unpacks to — as declared
    offset: int      # of its local header


class _Reader:
    """Reads of the archive file by position; one that reaches past its end is a damaged archive."""

    def __init__(self, fh: BinaryIO, size: int) -> None:
        self.fh = fh
        self.size = size

    def at(self, offset: int, count: int) -> bytes:
        if offset < 0 or count < 0 or offset + count > self.size:
            raise _damaged("a record points outside the file")
        self.fh.seek(offset)
        data = self.fh.read(count)
        if len(data) != count:
            raise _damaged("a record points outside the file")
        return data


# ── The directory ─────────────────────────────────────────────────────────────────────────

def _directory(z: _Reader) -> tuple[int, int, int]:
    """Where the archive's directory is and how many entries it declares: (offset, size, count).

    Read from the end record — the last thing in the file but for a comment of at most 65,535
    bytes — or from its ZIP64 form when the archive has one.
    """
    tail_at = max(0, z.size - (22 + 0xFFFF))
    tail = z.at(tail_at, z.size - tail_at)
    # The end record is the last signature whose comment length runs exactly to the end.
    at = tail.rfind(_END)
    while at >= 0 and (
        at + 22 > len(tail) or at + 22 + int.from_bytes(tail[at + 20:at + 22], "little") != len(tail)
    ):
        at = tail.rfind(_END, 0, at + 3)
    if at < 0:
        if z.size >= 4 and z.at(0, 4) == _LOCAL:
            raise _damaged("no end record (is the file complete?)")
        raise MemArchiveError("not a bundle: the path is a file, and it is not a ZIP archive")

    disk, directory_disk, here, count, size, offset = struct.unpack_from("<4H2L", tail, at + 4)
    end_at = tail_at + at
    if end_at >= 20 and z.at(end_at - 20, 4) == _END64_LOCATOR:
        _sig, end64_disk, end64_at, disks = struct.unpack("<4sLQL", z.at(end_at - 20, 20))
        record = z.at(end64_at, 56)
        if record[:4] != _END64:
            raise _damaged("bad ZIP64 end record")
        disk, directory_disk, here, count, size, offset = struct.unpack_from("<2L4Q", record, 16)
        if end64_disk != 0 or disks > 1:
            raise _unsupported("it spans several disks")
        end_at = end64_at
    if disk != 0 or directory_disk != 0 or here != count:
        raise _unsupported("it spans several disks")
    if offset + size > end_at:
        raise _damaged("its directory is out of range")
    return offset, size, count


def _zip64(extra: bytes, size: int, packed: int, offset: int, disk: int) -> tuple[int, int, int, int]:
    """ZIP64 (APPNOTE 4.5.3): a directory field that holds all ones has its real value in the
    entry's extra field — sizes, then offset, then disk, only the ones that did not fit."""
    if size != 0xFFFFFFFF and packed != 0xFFFFFFFF and offset != 0xFFFFFFFF and disk != 0xFFFF:
        return size, packed, offset, disk
    at = 0
    while at + 4 <= len(extra):
        header, length = struct.unpack_from("<2H", extra, at)
        body = extra[at + 4:at + 4 + length]
        at += 4 + length
        if header != 0x0001:
            continue
        need = 8 * ((size == 0xFFFFFFFF) + (packed == 0xFFFFFFFF) + (offset == 0xFFFFFFFF))
        if len(body) < need + (4 if disk == 0xFFFF else 0):
            break
        cursor = 0
        if size == 0xFFFFFFFF:
            size = int.from_bytes(body[cursor:cursor + 8], "little")
            cursor += 8
        if packed == 0xFFFFFFFF:
            packed = int.from_bytes(body[cursor:cursor + 8], "little")
            cursor += 8
        if offset == 0xFFFFFFFF:
            offset = int.from_bytes(body[cursor:cursor + 8], "little")
            cursor += 8
        if disk == 0xFFFF:
            disk = int.from_bytes(body[cursor:cursor + 4], "little")
        return size, packed, offset, disk
    raise _damaged("bad ZIP64 field in a directory entry")


def _is_safe(name: str) -> bool:
    """Whether an entry's path stays inside the folder it is unpacked into."""
    path = name[:-1] if name.endswith("/") else name
    return (
        BundlePath.is_safe(path)
        and "" not in path.split("/")
        and not any(ord(c) < 0x20 or ord(c) == 0x7F for c in path)
    )


def _entries(z: _Reader) -> list[_Entry]:
    """The archive's entries, each one checked against the limits and the rules above.

    Nothing has been written when this raises: an archive is accepted or refused on its
    directory alone, and only then unpacked.
    """
    offset, directory_size, declared = _directory(z)
    limit = max(0, MemLimits.max_archive_entries)
    file_limit = max(0, MemLimits.max_file_bytes)
    archive_limit = max(0, MemLimits.max_archive_bytes)
    if declared > limit:
        raise MemArchiveError(f"too many entries in archive (limit {limit})")

    entries: list[_Entry] = []
    seen: set[str] = set()
    packed_total = size_total = 0
    at, end = offset, offset + directory_size
    while at < end:
        # The count in the end record is a claim as well; the walk itself keeps the limit.
        if len(entries) == limit:
            raise MemArchiveError(f"too many entries in archive (limit {limit})")
        if end - at < 46:
            raise _damaged("bad directory entry")
        (sig, _made, _needed, flags, method, _time, _date, crc, packed, size,
         name_len, extra_len, comment_len, disk, _internal, external, local_at) = struct.unpack(
            "<4s6H3L5H2L", z.at(at, 46))
        if sig != _CENTRAL or at + 46 + name_len + extra_len + comment_len > end:
            raise _damaged("bad directory entry")
        if name_len > _MAX_PATH_BYTES:
            raise MemArchiveError(f"path too long in archive (limit {_MAX_PATH_BYTES} bytes)")
        raw_name = z.at(at + 46, name_len)
        extra = z.at(at + 46 + name_len, extra_len)
        at += 46 + name_len + extra_len + comment_len
        try:
            name = raw_name.decode("utf-8")
        except UnicodeDecodeError:
            raise MemArchiveError("archive entry name is not UTF-8") from None
        size, packed, local_at, disk = _zip64(extra, size, packed, local_at, disk)

        shown = _shown(name)
        if not _is_safe(name):
            raise MemArchiveError(f"unsafe path in archive: {shown}")
        if (external >> 16) & 0xF000 == 0xA000:
            raise MemArchiveError(f"symbolic link in archive: {shown}")
        if disk != 0:
            raise _unsupported("it spans several disks")
        if flags & _ENCRYPTED:
            raise _unsupported(f"encrypted entry: {shown}")
        if method not in (_STORED, _DEFLATED):
            raise _unsupported(f"compression method {method}: {shown}")
        if max(packed, size) > file_limit:
            raise MemArchiveError(f"archive entry exceeds size limit: {shown} (limit {file_limit} bytes)")
        # Both totals count: the unpacked one bounds the disk this takes, the packed one the
        # reading — entries may share their bytes, so the file's own size bounds neither.
        packed_total += packed
        size_total += size
        if max(packed_total, size_total) > archive_limit:
            raise MemArchiveError(f"archive exceeds size limit (limit {archive_limit} bytes)")
        key = name[:-1] if name.endswith("/") else name
        if key in seen:
            raise MemArchiveError(f"duplicate path in archive: {shown}")
        seen.add(key)
        entries.append(_Entry(name, raw_name, method, crc, packed, size, local_at))
    if len(entries) != declared:
        raise _damaged("its directory does not match its end record")
    return entries


def _bundle_root(entries: list[_Entry]) -> str:
    """The prefix of the bundle's files inside the archive: ``""`` when ``manifest.json`` is
    at the top level, ``"<folder>/"`` when the archive holds one top-level folder with the
    manifest in it. What macOS adds at the top level does not count as content."""
    names = {e.name for e in entries}
    if "manifest.json" in names:
        return ""
    tops: set[str | None] = set()
    for e in entries:
        first, slash, _rest = e.name.partition("/")
        if (slash and first == _MACOS_FOLDER) or (not slash and first == _MACOS_FILE):
            continue
        tops.add(first if slash else None)   # None: a file at the top level
    if len(tops) == 1 and None not in tops:
        root = f"{next(iter(tops))}/"
        if f"{root}manifest.json" in names:
            return root
    raise MemArchiveError(
        "no bundle in archive: manifest.json must be at its top level or in its single top-level folder")


# ── Unpacking ─────────────────────────────────────────────────────────────────────────────

def _unpack(z: _Reader, entry: _Entry, target: str) -> None:
    """Write one entry's bytes to ``target``, which must not exist yet."""
    shown = _shown(entry.name)
    sig, _needed, flags, method, _time, _date, _crc, _packed, _size, name_len, extra_len = struct.unpack(
        "<4s5H3L2H", z.at(entry.offset, 30))
    if (sig != _LOCAL or method != entry.method or flags & _ENCRYPTED
            or z.at(entry.offset + 30, name_len) != entry.raw_name):
        raise _damaged(f"entry does not match the directory: {shown}")
    start = entry.offset + 30 + name_len + extra_len
    if start + entry.packed > z.size:
        raise _damaged(f"entry data out of range: {shown}")
    if entry.method == _STORED and entry.packed != entry.size:
        raise _damaged(f"stored entry declares two sizes: {shown}")

    inflater = zlib.decompressobj(-15) if entry.method == _DEFLATED else None
    crc = written = 0
    left = entry.packed
    pending = b""
    z.fh.seek(start)
    with open(target, "xb") as out:
        while True:
            if not pending and left > 0:
                pending = z.fh.read(min(_CHUNK, left))
                if not pending:
                    raise _damaged("a record points outside the file")
                left -= len(pending)
            if inflater is None:
                data, pending = pending, b""
            else:
                # Ask for no more than one byte past the declared size: that is the budget the
                # limits were checked against, and what lies beyond it is not looked at.
                try:
                    data = inflater.decompress(pending, min(_CHUNK, entry.size - written + 1))
                except zlib.error:
                    raise _damaged(f"compressed data is corrupt: {shown}") from None
                pending = inflater.unconsumed_tail
            written += len(data)
            if written > entry.size:
                raise MemArchiveError(f"archive entry is larger than it declares: {shown}")
            crc = zlib.crc32(data, crc)
            out.write(data)
            if inflater is None:
                if left == 0:
                    break
            elif inflater.eof or (not data and not pending and left == 0):
                break
    if inflater is not None and not inflater.eof:
        raise _damaged(f"compressed data is corrupt: {shown}")
    if written != entry.size:
        raise _damaged(f"entry is shorter than it declares: {shown}")
    if crc != entry.crc:
        raise _damaged(f"CRC-32 mismatch: {shown}")


def _unpack_all(z: _Reader, entries: list[_Entry], root: str, scratch: str) -> None:
    """Unpack the bundle's entries — those under ``root`` — into the folder ``scratch``."""
    for entry in entries:
        first, slash, _rest = entry.name.partition("/")
        if slash and first == _MACOS_FOLDER:
            continue
        if not entry.name.startswith(root) or entry.name == root:
            continue
        relative = entry.name[len(root):]
        is_folder = relative.endswith("/")
        shown = _shown(entry.name)
        # The names were checked above; resolving through BundlePath also proves the file
        # lands inside ``scratch`` on this file system.
        target = BundlePath.safe_path(relative[:-1] if is_folder else relative, scratch)
        if target is None:
            raise MemArchiveError(f"unsafe path in archive: {shown}")
        try:
            if is_folder:
                os.makedirs(target, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                _unpack(z, entry, target)
        except FileExistsError:
            # Two entries that differ only in case, or in Unicode form, on a file system that
            # folds them — or a file where a folder is needed.
            raise MemArchiveError(f"duplicate path in archive: {shown}") from None
        except OSError as exc:
            raise MemArchiveError(f"cannot unpack archive entry: {shown}") from exc


def _remove(folder: str) -> None:
    """Remove the temporary folder and everything in it, as far as that can be done.

    Not :func:`shutil.rmtree`: it keeps a descriptor open for every level it has gone down,
    an archive may nest folders deeper than a process has descriptors, and the folder would
    then stay behind — silently. Only this module puts things in the folder, files and
    folders, so listing it one folder at a time and emptying it from the bottom up is enough.
    """
    folders = [folder]                      # every folder, a parent always before its children
    for current in folders:
        try:
            with os.scandir(current) as listing:
                children = list(listing)
        except OSError:
            continue
        for child in children:
            if child.is_dir(follow_symlinks=False):
                folders.append(child.path)
            else:
                try:
                    os.unlink(child.path)
                except OSError:
                    pass
    for current in reversed(folders):
        try:
            os.rmdir(current)
        except OSError:
            pass


@contextmanager
def open_bundle(path: str | os.PathLike) -> Iterator[str]:
    """The bundle folder behind ``path``, for the length of a ``with`` block.

    A folder — anything that is not a file — is yielded as it is. A file is read as a ZIP
    archive of a bundle: it is unpacked into a private temporary folder, that folder is
    yielded, and it is removed when the block ends. The bundle may sit at the archive's top
    level or in its single top-level folder.

    Raises :class:`MemArchiveError` when the file is not such an archive, or cannot be
    unpacked safely within ``MemLimits``.
    """
    source = os.fspath(path)
    if not os.path.isfile(source):
        yield source
        return
    scratch: str | None = None
    try:
        try:
            with open(source, "rb") as fh:
                z = _Reader(fh, os.fstat(fh.fileno()).st_size)
                entries = _entries(z)
                root = _bundle_root(entries)
                scratch = tempfile.mkdtemp(prefix="portable-memory-")
                _unpack_all(z, entries, root, scratch)
        except OSError as exc:
            raise MemArchiveError(f"cannot read archive: {exc.strerror or exc}") from exc
        yield scratch
    finally:
        if scratch is not None:
            _remove(scratch)

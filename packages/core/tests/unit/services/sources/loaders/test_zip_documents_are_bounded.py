# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A zip-type document is measured unpacked before a parser holds it in memory.

A 200 kB file of the DOCX, PPTX, XLSX or EPUB kind can unpack to gigabytes.
"""

from __future__ import annotations

import struct
import tracemalloc
import zipfile
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook

from chaoscypher_core.exceptions import LoaderFileTooLargeError, ValidationError
from chaoscypher_core.services.package.archive.extract import ArchiveSecurityError
from chaoscypher_core.services.sources.loaders.archive.extractor import ArchiveExtractor
from chaoscypher_core.services.sources.loaders.base import check_zip_document_size
from chaoscypher_core.services.sources.loaders.docx_loader import DOCXLoader
from chaoscypher_core.services.sources.loaders.epub_loader import EPUBLoader
from chaoscypher_core.services.sources.loaders.pptx_loader import PPTXLoader
from chaoscypher_core.services.sources.loaders.xlsx_loader import XLSXLoader
from chaoscypher_core.settings import EngineSettings, LoaderSettings


_LOADERS = [
    (DOCXLoader, "x.docx"),
    (PPTXLoader, "x.pptx"),
    (XLSXLoader, "x.xlsx"),
    (EPUBLoader, "x.epub"),
]
_CAP = 1_000_000


@pytest.fixture
def settings() -> EngineSettings:
    return EngineSettings(loader=LoaderSettings(max_unpacked_bytes=_CAP))


def _zip(path: Path, entries: dict[str, bytes], method: int = zipfile.ZIP_DEFLATED) -> Path:
    with zipfile.ZipFile(path, "w", method) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return path


@pytest.mark.parametrize(("loader", "name"), _LOADERS)
def test_a_document_that_unpacks_past_the_cap_is_refused(
    tmp_path: Path, settings: EngineSettings, loader: Any, name: str
) -> None:
    path = _zip(tmp_path / name, {"word/document.xml": b" " * (_CAP + 1)})
    assert path.stat().st_size < 10_000
    with pytest.raises(LoaderFileTooLargeError, match="max_unpacked_bytes"):
        loader(settings).load_document(str(path))


def test_the_unpacked_limit_is_its_own(tmp_path: Path) -> None:
    """It holds with the limit on the file itself switched off, and without settings."""
    assert LoaderSettings().max_unpacked_bytes == 200 * 1024 * 1024
    path = _zip(tmp_path / "x.docx", {"word/document.xml": b" " * (_CAP + 1)})
    off = LoaderSettings(max_disk_bytes=None, max_unpacked_bytes=_CAP)
    with pytest.raises(LoaderFileTooLargeError):
        check_zip_document_size(path, EngineSettings(loader=off))
    assert check_zip_document_size(path, None) is None
    small = LoaderSettings(max_disk_bytes=10, max_unpacked_bytes=_CAP * 2)
    with pytest.raises(LoaderFileTooLargeError, match="max_disk_bytes"):
        check_zip_document_size(path, EngineSettings(loader=small))


@pytest.mark.parametrize(("loader", "name"), _LOADERS)
def test_an_entry_that_understates_its_size_is_refused(
    tmp_path: Path, settings: EngineSettings, loader: Any, name: str
) -> None:
    path = _zip(tmp_path / name, {"word/document.xml": b" " * (_CAP * 5)})
    raw = path.read_bytes().replace(struct.pack("<L", _CAP * 5), struct.pack("<L", 10))
    path.write_bytes(raw)
    with pytest.raises(LoaderFileTooLargeError):
        loader(settings).load_document(str(path))


def _damage(path: Path, part: str) -> None:
    """Overwrite the first packed bytes of a part with ones no decoder accepts."""
    with zipfile.ZipFile(path) as zf:
        info = zf.getinfo(part)
    raw = bytearray(path.read_bytes())
    name_length, extra_length = struct.unpack_from("<HH", raw, info.header_offset + 26)
    start = info.header_offset + 30 + name_length + extra_length
    raw[start : start + 4] = b"\xff" * 4
    path.write_bytes(raw)


def _workbook(path: Path) -> Path:
    book = Workbook()
    book.active.append(["kept"])
    book.save(path)
    with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("docProps/thumbnail.jpeg", b"picture " * 100)
    return path


def test_a_damaged_part_that_nobody_reads_does_no_harm(
    tmp_path: Path, settings: EngineSettings
) -> None:
    path = _workbook(tmp_path / "x.xlsx")
    _damage(path, "docProps/thumbnail.jpeg")
    assert check_zip_document_size(path, settings) == "docProps/thumbnail.jpeg"
    (document,) = XLSXLoader(settings).load_document(str(path))
    assert "kept" in document["content"]


def test_a_damaged_part_that_is_read_is_named(tmp_path: Path, settings: EngineSettings) -> None:
    path = _workbook(tmp_path / "x.xlsx")
    _damage(path, "xl/worksheets/sheet1.xml")
    with pytest.raises(ValidationError, match=r"damaged.*xl/worksheets/sheet1\.xml"):
        XLSXLoader(settings).load_document(str(path))


def test_damaged_parts_count_towards_the_limit(tmp_path: Path, settings: EngineSettings) -> None:
    """Parts that lie about their size, each small enough, are still summed as they unpack."""
    size = _CAP // 2
    path = _zip(tmp_path / "x.docx", {f"{n}.xml": b" " * size for n in range(3)})
    path.write_bytes(path.read_bytes().replace(struct.pack("<L", size), struct.pack("<L", 10)))
    with pytest.raises(LoaderFileTooLargeError):
        check_zip_document_size(path, settings)


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
@pytest.mark.parametrize(("loader", "name"), _LOADERS)
def test_a_compression_these_formats_do_not_use_is_refused(
    tmp_path: Path, settings: EngineSettings, loader: Any, name: str, method: int
) -> None:
    path = _zip(tmp_path / name, {"word/document.xml": b"x"}, method)
    with pytest.raises(ValidationError, match="compression"):
        loader(settings).load_document(str(path))


def test_an_epub_chapter_listed_many_times_counts_each_time(
    tmp_path: Path, settings: EngineSettings
) -> None:
    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf"><manifest>'
        '<item id="c" href="c.xhtml" media-type="application/xhtml+xml"/></manifest>'
        f"<spine>{'<itemref idref="c"/>' * 200}</spine></package>"
    )
    container = (
        '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
        '<rootfile full-path="c.opf"/></rootfiles></container>'
    )
    chapter = b"<html><body><p>" + b"word " * 2_000 + b"</p></body></html>"
    path = _zip(
        tmp_path / "x.epub",
        {
            "META-INF/container.xml": container.encode(),
            "c.opf": opf.encode(),
            "c.xhtml": chapter,
        },
    )
    with pytest.raises(LoaderFileTooLargeError):
        EPUBLoader(settings).load_document(str(path))


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_an_archive_takes_only_the_compression_that_can_be_unpacked_in_steps(
    tmp_path: Path, method: int
) -> None:
    """The other decoders return all they make of one read: 616 MB under a 2 MB cap."""
    path = _zip(tmp_path / "a.zip", {"a.txt": b"\0" * 300_000_000}, method)
    raw = path.read_bytes().replace(struct.pack("<L", 300_000_000), struct.pack("<L", 1_000))
    path.write_bytes(raw)
    out = tmp_path / "out"
    out.mkdir()
    tracemalloc.start()
    try:
        with pytest.raises(ArchiveSecurityError, match="compression"):
            ArchiveExtractor(EngineSettings(), max_size=2_000_000, max_files=10).extract(path, out)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 20_000_000

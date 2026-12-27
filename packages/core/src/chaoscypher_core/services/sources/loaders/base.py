# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Base Loader Protocol.

Defines the interface that all document loaders must implement.
Users can create custom loaders by implementing this protocol and
adding their loader file to the loaders/ directory.

Example Custom Loader:
    ```python
    # loaders/my_custom_loader.py
    from chaoscypher_core.services.sources.loaders.base import BaseLoader
    from chaoscypher_core.plugins import PluginMetadata

    class MyCustomLoader(BaseLoader):
        @property
        def metadata(self) -> PluginMetadata:
            return PluginMetadata(
                plugin_id="my_custom",
                name="My Custom Loader",
                description="Loads .xyz and .custom files",
                category="loader",
            )

        @property
        def supported_extensions(self) -> List[str]:
            return ['.xyz', '.custom']

        def load_document(self, filepath: str) -> List[Dict[str, Any]]:
            # Custom loading logic here
            pass
    ```

The loader will be automatically discovered and registered by the LoaderRegistry.
"""

from __future__ import annotations

import copy
import functools
import zipfile
import zlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from chaoscypher_core.exceptions import LoaderFileTooLargeError, ValidationError


if TYPE_CHECKING:
    from collections.abc import Callable

    from chaoscypher_core.plugins import PluginMetadata
    from chaoscypher_core.settings import EngineSettings


# How much of a zip's part is unpacked at a time to measure it.
_STEP_BYTES = 1024 * 1024
# What ``zipfile`` raises on a part that is damaged, cut short, encrypted or of a kind
# it cannot read (``NotImplementedError`` is a ``RuntimeError``).
_UNREADABLE_PART = (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError)


class _HasSettings(Protocol):
    """A loader, as far as its guard needs it."""

    settings: EngineSettings | None


class BaseLoader(Protocol):
    """Protocol that all document loaders must implement.

    Loaders are auto-discovered from the loaders/ directory and registered
    based on their supported_extensions property.

    Attributes:
        metadata: Plugin metadata (optional, for standardized plugin info).
        supported_extensions: List of file extensions this loader handles (e.g., ['.pdf', '.txt'])

    Methods:
        load_document: Load a document and return raw content
        supports_ocr: Whether this loader supports OCR (optional, defaults to False)

    """

    @property
    def metadata(self) -> PluginMetadata:
        """Get plugin metadata (optional).

        Returns:
            PluginMetadata instance with loader information.

        Note:
            This property is optional for backwards compatibility.
            New loaders should implement it for consistent metadata.
        """
        ...

    @property
    def supported_extensions(self) -> list[str]:
        """File extensions this loader supports.

        Returns:
            List of extensions (e.g., ['.pdf', '.PDF'])

        Example:
            >>> loader.supported_extensions
            ['.pdf', '.PDF']

        """
        ...

    def load_document(self, filepath: str) -> list[dict[str, Any]]:
        """Load a document and return raw content.

        Args:
            filepath: Path to the file to load

        Returns:
            List of document chunks, each with:
                - content: str - The document text
                - metadata: Dict[str, Any] - Document metadata

        Raises:
            ValidationError: If the file cannot be parsed or yields no usable
                content (wrap the parser library's own exception with
                ``raise ValidationError(...) from exc``).
            ExternalServiceError: If an external parse/transcription service
                fails.
            LoaderFileTooLargeError: If the file exceeds
                ``settings.loader.max_disk_bytes`` (raised by
                ``check_loader_file_size``).

        Note:
            Raise only ``ChaosCypherException`` subclasses from
            ``chaoscypher_core.exceptions``. Bare stdlib raises
            (``ValueError``, ``FileNotFoundError``, ...) are banned in this
            tree by CC045 and reach clients as an unstructured HTTP 500.
            Loaders do not need to check for a missing path: ``LoaderRegistry``
            verifies existence and raises ``NotFoundError`` before dispatching.

        Example:
            >>> chunks = loader.load_document('/path/to/file.pdf')
            >>> chunks[0].keys()
            dict_keys(['content', 'metadata'])

        """
        ...

    def supports_ocr(self) -> bool:
        """Check if this loader supports OCR for scanned documents.

        Returns:
            True if OCR is supported, False otherwise

        Note:
            Default implementation returns False.
            Override this method if your loader supports OCR.

        """
        return False


def documents_to_dict(documents: list[Any]) -> list[dict[str, Any]]:
    """Convert LangChain Documents to dictionaries.

    Args:
        documents: List of LangChain Document objects with page_content and metadata.

    Returns:
        List of dicts with 'content' and 'metadata' keys.

    """
    return [{"content": doc.page_content, "metadata": doc.metadata} for doc in documents]


def check_loader_file_size(
    filepath: str | Path,
    settings: EngineSettings | None,
) -> None:
    """Reject files larger than ``settings.loader.max_disk_bytes`` before parsing.

    Called from each loader's ``load_document`` BEFORE the heavyweight
    parser (pypdf, python-docx, full-text read) is invoked. A malicious
    or accidental multi-GB upload would otherwise materialise into RAM
    at 5-10x disk size and OOM-kill the worker — the source would then
    be stuck in ``extracting`` with no operator-visible reason.

    No-op when:
    - ``settings`` is None (used in standalone tests or CLI flows that
      construct loaders without a settings instance);
    - ``settings.loader.max_disk_bytes`` is None (cap explicitly
      disabled for trusted single-user deployments).

    Args:
        filepath: Path to the file on disk.
        settings: EngineSettings instance, or None to skip the check.

    Raises:
        LoaderFileTooLargeError: If the file exceeds the configured cap.
    """
    if settings is None or settings.loader.max_disk_bytes is None:
        return
    path = Path(filepath)
    size = path.stat().st_size
    if size > settings.loader.max_disk_bytes:
        raise LoaderFileTooLargeError(
            filename=path.name,
            actual_bytes=size,
            max_bytes=settings.loader.max_disk_bytes,
        )


def max_unpacked_bytes(settings: EngineSettings | None) -> int:
    """What a zip-type document may unpack to; the default holds without settings."""
    from chaoscypher_core.settings import LoaderSettings

    return (settings.loader if settings is not None else LoaderSettings()).max_unpacked_bytes


def reads_zip_document[L: _HasSettings](
    load: Callable[[L, str], list[dict[str, Any]]],
) -> Callable[[L, str], list[dict[str, Any]]]:
    """Guard the ``load_document`` of a zip-type format (DOCX, PPTX, XLSX, EPUB).

    The file and what it unpacks to are measured before the parser runs. A damaged part
    that the parser never reads does no harm; when it does read one, the error is a
    ``ValidationError`` that names the part.
    """

    @functools.wraps(load)
    def guarded(self: L, filepath: str) -> list[dict[str, Any]]:
        damaged = check_zip_document_size(filepath, self.settings)
        try:
            return load(self, filepath)
        except _UNREADABLE_PART as exc:
            if damaged is None:
                raise
            msg = f"File '{Path(filepath).name}' is damaged: its part '{damaged}' cannot be read"
            raise ValidationError(msg, field="content") from exc

    return guarded


def check_zip_document_size(filepath: str | Path, settings: EngineSettings | None) -> str | None:
    """Reject a zip-type document that is too large, packed or unpacked.

    Its parser holds the unpacked parts in memory, and a file of a few hundred kB can
    unpack to gigabytes, so ``settings.loader.max_unpacked_bytes`` holds for their sum. The
    sizes a zip lists are its own claim, and a reader unpacks a part before it finds the
    claim false: every part is therefore unpacked once here, a little at a time, and what
    comes out is counted, whatever the zip lists.

    A file that is no zip at all passes: its parser reports that in its own words.

    Returns:
        The first part that is damaged or not of the size and checksum listed, or None.

    Raises:
        LoaderFileTooLargeError: If the file or its unpacked parts exceed their cap.
        ValidationError: If a part uses a compression these formats do not have (its
            decoder could not be kept to small steps).
    """
    check_loader_file_size(filepath, settings)
    limit = max_unpacked_bytes(settings)
    path = Path(filepath)
    unpacked = 0
    damaged: str | None = None
    try:
        with zipfile.ZipFile(path) as zf:
            for part in zf.infolist():
                if part.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    msg = f"File '{path.name}' uses a compression its format does not allow"
                    raise ValidationError(msg, field="content")
                size, intact = _unpacked_size(zf, part, limit - unpacked)
                unpacked += size
                if unpacked > limit:
                    raise LoaderFileTooLargeError(
                        filename=path.name,
                        actual_bytes=unpacked,
                        max_bytes=limit,
                        unpacked=True,
                    )
                if not intact and damaged is None:
                    damaged = part.filename
    except zipfile.BadZipFile:
        return None
    return damaged


def _unpacked_size(zf: zipfile.ZipFile, part: zipfile.ZipInfo, limit: int) -> tuple[int, bool]:
    """How many bytes a part holds, counted no further than just past ``limit``.

    The second value says whether it could be read to its end and is what the zip lists.
    """
    # ``zipfile`` cuts what it returns to the size listed, after unpacking it. Read
    # through a copy that lists more than the limit, the part shows its true size.
    probe = copy.copy(part)
    probe.file_size = limit + 1
    del probe.CRC
    size = checksum = 0
    try:
        with zf.open(probe) as content:
            while piece := content.read(_STEP_BYTES):
                size += len(piece)
                checksum = zlib.crc32(piece, checksum)
    except _UNREADABLE_PART:
        return size, False
    return size, size == part.file_size and checksum == part.CRC


__all__ = [
    "BaseLoader",
    "check_loader_file_size",
    "check_zip_document_size",
    "documents_to_dict",
    "max_unpacked_bytes",
    "reads_zip_document",
]

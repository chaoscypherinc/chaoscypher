# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Which media types each file extension travels as: one table for every upload gate.

The settings' default upload allowlist, the extension a fetched URL is stored
under and the file types the web picker offers (``GET /sources/formats``) all
come from :data:`EXTENSION_MEDIA_TYPES`; a test holds it to the built-in
loaders, so no gate can offer a format nothing reads. A leaf, so ``settings``
reads it without importing a service.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from types import MappingProxyType


#: What a browser names a file whose type it does not know.
UNKNOWN_MEDIA_TYPE = "application/octet-stream"

#: Every extension a built-in loader reads, and the media types clients send for
#: it. Where extensions share a type, the first one listed is the one a fetched
#: URL of that type is stored under.
EXTENSION_MEDIA_TYPES: MappingProxyType[str, tuple[str, ...]] = MappingProxyType(
    {
        ".txt": ("text/plain",),
        ".log": ("text/plain",),
        ".md": ("text/markdown",),
        ".html": ("text/html",),
        ".htm": ("text/html",),
        ".xhtml": ("application/xhtml+xml",),
        ".rst": ("text/x-rst", "text/prs.fallenstein.rst"),
        ".rest": ("text/x-rst", "text/prs.fallenstein.rst"),
        ".csv": ("text/csv",),
        ".json": ("application/json",),
        ".jsonl": ("application/x-ndjson", "application/jsonl"),
        ".ndjson": ("application/x-ndjson",),
        ".pdf": ("application/pdf",),
        ".epub": ("application/epub+zip",),
        ".docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",),
        ".xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",),
        ".xlsm": ("application/vnd.ms-excel.sheet.macroenabled.12",),
        ".pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation",),
        ".zip": ("application/zip", "application/x-zip-compressed"),
        ".tar.gz": ("application/gzip", "application/x-tar"),
        ".tgz": ("application/gzip", "application/x-tar"),
        ".jpg": ("image/jpeg",),
        ".jpeg": ("image/jpeg",),
        ".png": ("image/png",),
        ".gif": ("image/gif",),
        ".webp": ("image/webp",),
        ".tiff": ("image/tiff",),
        ".tif": ("image/tiff",),
        ".bmp": ("image/bmp",),
        ".mp3": ("audio/mpeg",),
        ".wav": ("audio/wav", "audio/x-wav"),
        ".m4a": ("audio/mp4", "audio/x-m4a"),
        ".flac": ("audio/flac", "audio/x-flac"),
        ".ogg": ("audio/ogg",),
        ".wma": ("audio/x-ms-wma",),
        ".aac": ("audio/aac",),
        ".mp4": ("video/mp4",),
        ".mkv": ("video/x-matroska",),
        ".avi": ("video/x-msvideo",),
        ".mov": ("video/quicktime",),
        ".webm": ("video/webm",),
        ".wmv": ("video/x-ms-wmv",),
        ".flv": ("video/x-flv",),
    }
)

#: Types that say too little to name a fetched file by. Python clients label an
#: uploaded ``.tar.gz`` ``application/x-tar`` (its name tells what it is), but a
#: server that answers with it sends a plain tar, which no loader reads.
UPLOAD_ONLY_MEDIA_TYPES: frozenset[str] = frozenset({"application/x-tar"})

#: The formats an upload or a URL import accepts unless the operator widens
#: ``batching.upload_content_type_allowlist``. The others (audio, video, TIFF,
#: BMP, XHTML, reStructuredText, macro workbooks) have a loader, and the CLI
#: reads them from disk, but the network gate is closed to them by default.
DEFAULT_UPLOAD_EXTENSIONS: tuple[str, ...] = (
    ".txt",
    ".log",
    ".md",
    ".html",
    ".htm",
    ".csv",
    ".json",
    ".jsonl",
    ".ndjson",
    ".pdf",
    ".epub",
    ".docx",
    ".xlsx",
    ".pptx",
    ".zip",
    ".tar.gz",
    ".tgz",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
)


def default_upload_media_types() -> list[str]:
    """The media types of :data:`DEFAULT_UPLOAD_EXTENSIONS`, each once."""
    return list(
        dict.fromkeys(
            media_type
            for extension in DEFAULT_UPLOAD_EXTENSIONS
            for media_type in EXTENSION_MEDIA_TYPES[extension]
        )
    )


def extension_for_media_type(media_type: str) -> str | None:
    """The extension a fetched file of ``media_type`` is stored under, or None when no loader reads it."""
    wanted = media_type.lower()
    if wanted in UPLOAD_ONLY_MEDIA_TYPES:
        return None
    return next(
        (ext for ext, media_types in EXTENSION_MEDIA_TYPES.items() if wanted in media_types),
        None,
    )


def uploadable_extensions(readable: Iterable[str], allowlist: Collection[str]) -> list[str]:
    """The extensions an upload gets through with: a loader reads them and the allowlist lets them in.

    Args:
        readable: The extensions the registered loaders read, in any case.
        allowlist: ``batching.upload_content_type_allowlist`` (``*``: no check).

    Returns:
        Lower-case extensions, sorted. A plugin's extension the table does not
        know counts as :data:`UNKNOWN_MEDIA_TYPE`, which is what a browser
        sends for it.
    """
    extensions = sorted({extension.lower() for extension in readable})
    if "*" in allowlist:
        return extensions
    return [
        extension
        for extension in extensions
        if any(
            media_type in allowlist
            for media_type in EXTENSION_MEDIA_TYPES.get(extension, (UNKNOWN_MEDIA_TYPE,))
        )
    ]


__all__ = [
    "DEFAULT_UPLOAD_EXTENSIONS",
    "EXTENSION_MEDIA_TYPES",
    "UNKNOWN_MEDIA_TYPE",
    "UPLOAD_ONLY_MEDIA_TYPES",
    "default_upload_media_types",
    "extension_for_media_type",
    "uploadable_extensions",
]

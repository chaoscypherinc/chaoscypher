# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Namespace Merger - Merges knowledge from multiple packages.

Builds the composition's runtime database — a real Chaos Cypher SQLite
database at ``<output_dir>/databases/default`` — by importing each resolved
CCX 3.0 package through the same ``CcxImporter`` that ``chaoscypher graph
package load`` and ``chaoscypher mount`` use. Every entity, relationship,
source, chunk and citation lands with its stable CCX IRI intact, so the
composed database answers with the same citations as the packages it was
built from.

How packages meet: templates are unified by name (the importer keys them
on ``(name, template_type)``), and entities, relationships, sources and
chunks are upserted by their stable CCX IRIs — independently built packages
never collide, and a same-IRI record present in several packages is stored
once with the later package winning. ``settings.merge_strategy`` is recorded
in ``composition.json`` but does not change that result today; it is kept
as the seam for cross-package entity resolution.

Example:
    from chaoscypher_core.services.compose import NamespaceMerger, MergeStrategy

    merger = NamespaceMerger(
        output_dir=Path(".chaoscypher/db"),
        strategy=MergeStrategy.NAMESPACE,
    )

    result = await merger.merge(resolved_packages)
    print(f"Merged {result.total_entities} entities")
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import shutil
import zipfile
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.database.engine import evict_engines_under, remove_database_dir
from chaoscypher_core.database.errors import describe_database_error
from chaoscypher_core.exceptions import ChaosCypherException
from chaoscypher_core.services.compose.models import (
    CompositionResult,
    MergeStrategy,
    ResolvedPackage,
)


if TYPE_CHECKING:
    from pathlib import Path

    from chaoscypher_core.settings import EngineSettings


logger = structlog.get_logger(__name__)

# The composed database is always the output directory's ``default`` database,
# which is what ``compose up`` serves and ``compose run`` points tools at.
COMPOSED_DATABASE_NAME = "default"

# Written next to ``databases/`` after a successful merge: what went in.
COMPOSITION_MANIFEST_FILENAME = "composition.json"

# In a finished clean build's folder: the composition it replaces, until the swap is done.
_REPLACED = "replaced"

# The first thing a clean build writes in its folder, and the last thing to go: a folder
# of that name without it is somebody else's, and is neither moved nor deleted.
_BUILD_MARKER = ".compose-build"


def composition_is_complete(output_dir: Path) -> bool:
    """Whether ``output_dir`` holds a composition whose last build finished.

    An upsert build keeps a copy of the composition beside it until it is done, and a
    clean build waits in :func:`ready_dir` until it is swapped in: either one still
    there means a build was cut off.
    """
    return (
        (output_dir / "databases" / COMPOSED_DATABASE_NAME).exists()
        and (output_dir / COMPOSITION_MANIFEST_FILENAME).exists()
        and not snapshot_dir(output_dir).exists()
        and not ready_dir(output_dir).exists()
    )


def snapshot_dir(output_dir: Path) -> Path:
    """The pre-build copy of the composition an upsert build may restore."""
    return output_dir / f".{COMPOSED_DATABASE_NAME}.pre-build"


def staging_dir(output_dir: Path) -> Path:
    """Where a clean build writes; nothing in it is ever served."""
    return output_dir / f".{COMPOSED_DATABASE_NAME}.building"


def ready_dir(output_dir: Path) -> Path:
    """A finished clean build on its way to the composition's place (:func:`finish_swap`)."""
    return output_dir / f".{COMPOSED_DATABASE_NAME}.ready"


def unmarked_database(output_dir: Path) -> Path | None:
    """The database folder here that no build is known to have made, or None.

    A build leaves its manifest, so a database without one may be anybody's (an output
    directory that is a normal data folder). An empty folder holds nothing to lose.
    """
    database = output_dir / "databases" / COMPOSED_DATABASE_NAME
    if not database.is_dir() or not any(database.iterdir()):
        return None
    marks = (output_dir, snapshot_dir(output_dir))
    if any((mark / COMPOSITION_MANIFEST_FILENAME).exists() for mark in marks):
        return None
    return database


def finish_swap(output_dir: Path) -> bool:
    """Put a finished clean build in the composition's place; False when none is waiting.

    Renames only, each step skipped when it is already done, so a swap that was cut off
    is finished by the next build. The manifest goes last, so a folder that holds one is
    a finished build with something left to move, and nothing is moved out of any other.

    Raises:
        OSError: When a step fails; :func:`ready_dir` then still holds what is not in place.
        MergerError: When the folder there is not known to be a build's.
    """
    ready = ready_dir(output_dir)
    if not ready.exists():
        return False
    live = output_dir / "databases" / COMPOSED_DATABASE_NAME
    built = ready / "databases" / COMPOSED_DATABASE_NAME
    manifest = ready / COMPOSITION_MANIFEST_FILENAME
    if manifest.exists():
        if built.exists():
            evict_engines_under(live)
            if live.exists():
                live.rename(ready / _REPLACED)
            live.parent.mkdir(parents=True, exist_ok=True)
            built.rename(live)
        (ready / _BUILD_MARKER).touch()
        manifest.replace(output_dir / COMPOSITION_MANIFEST_FILENAME)
    elif built.exists() or not (ready / _BUILD_MARKER).exists():
        raise MergerError(_not_a_builds_folder(ready))
    # Under the staging name it no longer counts as waiting, and the next build clears it.
    ready.rename(staging_dir(output_dir))
    return True


def _not_a_builds_folder(folder: Path) -> str:
    """The refusal of a folder that has a build's name and is not known to be one's."""
    return (
        f"{folder} is not known to be left by `compose build`, so it was left alone and "
        "nothing was built. Move it away, or delete it if you do not need it, and build again"
    )


def clear_staging(output_dir: Path) -> None:
    """Delete the staging folder, if any: a cut-off build's output, or a replaced composition.

    Raises:
        OSError: When it cannot be deleted.
        MergerError: When a build did not make it (no marker, and not empty).
    """
    staging = staging_dir(output_dir)
    if not staging.exists():
        return
    marker = staging / _BUILD_MARKER
    held = [entry for entry in staging.iterdir() if entry != marker]
    if held and not marker.exists():
        raise MergerError(_not_a_builds_folder(staging))
    evict_engines_under(staging)
    for entry in held:  # the marker last, so a clearing that is cut off can be repeated
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    remove_database_dir(staging)


class MergerError(ChaosCypherException):
    """Error during package merging.

    Attributes:
        package: Package that caused the error.
    """

    def __init__(
        self,
        message: str,
        package: str | None = None,
        details: dict | None = None,
    ) -> None:
        """Initialize merger error.

        Args:
            message: Error description.
            package: Package that caused the error.
            details: Additional error details.
        """
        error_details = details or {}
        if package:
            error_details["package"] = package
        super().__init__(message=message, code="MERGER_ERROR", details=error_details)
        self.package = package


class NamespaceMerger:
    """Merges resolved packages into one runtime database.

    Attributes:
        output_dir: Directory holding the composed ``databases/default``.
        strategy: How templates and same-IRI entities are reconciled.
    """

    def __init__(
        self,
        output_dir: Path,
        strategy: MergeStrategy = MergeStrategy.NAMESPACE,
        settings: EngineSettings | None = None,
    ) -> None:
        """Initialize namespace merger.

        Args:
            output_dir: Directory for the merged database.
            strategy: Merge strategy to use.
            settings: The engine settings the build runs under (the configured embedding
                provider among them); None builds with the engine's defaults. Until
                2026-10-20 the build always ran on defaults, so the configured embedder was
                ignored and every build embedded on the local CPU model.
        """
        self.output_dir = output_dir
        self.strategy = strategy
        self.settings = settings
        # The folder the current merge writes: the composition's own for an upsert build,
        # one in the staging folder for a clean build.
        self._build_dir = self.database_dir
        # Import stats of the current merge, consumed by the indexing pass.
        self._import_stats: list[Any] = []

    @property
    def database_dir(self) -> Path:
        """Directory of the composed runtime database."""
        return self.output_dir / "databases" / COMPOSED_DATABASE_NAME

    @property
    def database_file(self) -> Path:
        """The composed SQLite file."""
        return self.database_dir / "app.db"

    @property
    def build_file(self) -> Path:
        """The SQLite file the current merge writes (:attr:`database_file` for an upsert build)."""
        return self._build_dir / "app.db"

    def package_failure_message(self, package_name: str, exc: BaseException) -> str:
        """The one-line error a failed package import adds to the build result.

        A database failure reads as a sentence naming the composed database and
        the step (never SQLAlchemy's SQL text and link, whose last line was all a
        caller keeping only the tail of the output ever saw); any other error
        keeps its own message. The full exception goes to the log.
        """
        detail = describe_database_error(
            exc, db_path=self.build_file, step=f"importing package {package_name}"
        )
        return f"Failed to merge {package_name}: {detail or exc}"

    async def merge(
        self,
        packages: list[ResolvedPackage],
        clean: bool = True,
    ) -> CompositionResult:
        """Merge multiple packages into a unified database.

        Args:
            packages: List of resolved packages to merge, in order.
            clean: Whether the result replaces the composition there. It is built in a
                staging folder and swapped in at the end, so a build that fails leaves
                the previous composition as it was.

        Returns:
            CompositionResult with merge statistics.
        """
        logger.info(
            "merger_starting",
            package_count=len(packages),
            strategy=self.strategy.value,
            output_dir=str(self.output_dir),
        )

        errors: list[str] = []
        warnings: list[str] = []
        packages_included: list[str] = []
        package_records: list[dict[str, Any]] = []
        total_entities = 0
        total_relationships = 0
        self._import_stats = []

        # Taken before the build touches anything, so a copy that fails (a
        # full disk) leaves the composition exactly as it was.
        snapshot, setup_error = self._prepare_build(clean, warnings)
        if setup_error is not None:
            return CompositionResult(
                success=False,
                output_dir=self.output_dir,
                errors=[setup_error],
                warnings=warnings,
            )
        try:
            # Only the composed database and its manifest are ever replaced. The
            # resolver cache (filled moments ago), the runtime settings, the pid
            # record and the server log all live in the same output directory.
            if clean:
                staging = staging_dir(self.output_dir)
                staging.mkdir(parents=True, exist_ok=True)
                (staging / _BUILD_MARKER).touch()
            self._build_dir.mkdir(parents=True, exist_ok=True)

            # The Engine builds the schema through the Alembic runner (never a
            # bare create_all), so the database `compose up` serves is exactly
            # what Cortex's own init_database would produce.
            from chaoscypher_core.bootstrap import Engine

            engine = Engine(data_dir=self._build_dir, settings=self._build_settings(clean))
            try:
                for pkg in packages:
                    try:
                        stats = await self._merge_package(engine, pkg)
                    except Exception as e:
                        errors.append(self.package_failure_message(pkg.name, e))
                        logger.exception("merger_package_failed", package=pkg.name)
                        continue

                    packages_included.append(f"{pkg.name}:{pkg.version}")
                    warnings.extend(f"{pkg.name}: {w}" for w in stats["warnings"])
                    package_records.append(
                        {
                            "name": pkg.name,
                            "version": pkg.version,
                            "namespace": pkg.namespace,
                            "entities": stats["entities"],
                            "relationships": stats["relationships"],
                            "sources": stats["sources"],
                            "citations": stats["citations"],
                        }
                    )
                    logger.info(
                        "merger_package_merged",
                        package=pkg.name,
                        entities=stats["entities"],
                        relationships=stats["relationships"],
                        sources=stats["sources"],
                    )

                # Totals come from the database, not the per-package counters:
                # under MERGE / REPLACE a same-IRI entity present in several
                # packages is stored once.
                total_entities = engine.graph_repository.count_nodes()
                total_relationships = engine.graph_repository.count_edges()

                if not errors:
                    await self._index_for_search(engine, warnings)
            finally:
                engine.close()

            if errors:
                # Never leave a half-built database behind.
                self._discard_after_failure(snapshot, errors)
            else:
                self._write_composition_manifest(
                    package_records, total_entities, total_relationships
                )
                if clean:
                    self._swap_in(errors, warnings)
                else:
                    self._retire_snapshot(warnings)

            success = not errors
            logger.info(
                "merger_completed",
                success=success,
                total_entities=total_entities,
                total_relationships=total_relationships,
                packages=packages_included,
            )
            return CompositionResult(
                success=success,
                output_dir=self.output_dir,
                packages_included=packages_included,
                total_entities=total_entities,
                total_relationships=total_relationships,
                errors=errors,
                warnings=warnings,
            )

        except Exception as e:
            logger.exception("merger_failed")
            described = describe_database_error(
                e, db_path=self.build_file, step="building the composed database"
            )
            # The packages that failed before this keep their own lines, first.
            failure = [*errors, f"Merge failed: {described or e}"]
            self._discard_after_failure(snapshot, failure)
            return CompositionResult(
                success=False,
                output_dir=self.output_dir,
                packages_included=packages_included,
                total_entities=total_entities,
                total_relationships=total_relationships,
                errors=failure,
                warnings=warnings,
            )
        except BaseException:
            # Ctrl+C, a cancelled task: put the composition back, then let the
            # interruption through (never a cleanup error raised over it). Were
            # this skipped, the partial database would stay live with the good
            # copy beside it.
            logger.warning("merger_interrupted")
            self._discard_after_failure(snapshot, [])
            raise

    def _prepare_build(self, clean: bool, warnings: list[str]) -> tuple[Path | None, str | None]:
        """Recover from an interrupted build, then set up where this one writes.

        An upsert build (``clean=False``) merges into the composition that
        already exists — and into whatever an MCP host wrote into it since —
        so a failure must put that composition back, not delete it. A clean
        build writes in the staging folder and leaves the composition alone until
        it is done, so it takes no copy.

        Returns:
            ``(snapshot, None)`` to go ahead (``snapshot`` None when there is
            nothing to restore), or ``(None, error)`` when the build must not
            start; the composition is then left as it was.
        """
        self._build_dir = self.database_dir
        try:
            finish_swap(self.output_dir)
            clear_staging(self.output_dir)
        except OSError as e:
            path, reason = self._log_cleanup_failure(e, None)
            return None, (
                f"could not clear what an earlier build left at {path}: {reason}. "
                "The composition was not touched"
            )
        except MergerError as e:
            return None, e.message
        try:
            if self._restore_interrupted_build():
                warnings.append(
                    "An earlier build was interrupted; its partial output was "
                    "discarded and the composition it started from restored."
                )
        except Exception as e:
            logger.exception("merger_recovery_failed", snapshot=str(self._snapshot_dir))
            return None, (
                f"An earlier build was interrupted and its copy of the composition, "
                f"{self._snapshot_dir}, could not be restored: {e}. Nothing was changed; "
                f"move its 'database' folder to {self.database_dir} by hand, or build "
                f"without --no-clean."
            )
        if clean:
            staging = staging_dir(self.output_dir)
            self._build_dir = staging / "databases" / COMPOSED_DATABASE_NAME
            return None, None
        try:
            return self._snapshot_build_artefacts(), None
        except Exception as e:
            logger.exception("merger_snapshot_failed")
            return None, (
                f"Could not copy the existing composition aside before merging into it, "
                f"so nothing was changed: {e}"
            )

    def _build_settings(self, clean: bool) -> EngineSettings | None:
        """The settings the build opens its database with.

        A clean build's data folder is the staging one, which goes away: its caches are
        pointed at the output directory's, where the next build finds them.
        """
        if self.settings is None or not clean:
            return self.settings
        settings = self.settings.model_copy(deep=True)
        settings.cache.dir = str(settings.cache.resolved_dir(self.output_dir))
        return settings

    def _swap_in(self, errors: list[str], warnings: list[str]) -> None:
        """Put the finished clean build in place; a failure is added to ``errors``.

        When the new database could not be moved in, the previous composition is put back.
        """
        staging, ready = staging_dir(self.output_dir), ready_dir(self.output_dir)
        try:
            evict_engines_under(staging)
            staging.rename(ready)
            finish_swap(self.output_dir)
        except OSError as exc:
            path, reason = self._log_cleanup_failure(exc, None)
            replaced = ready / _REPLACED
            if (ready / "databases" / COMPOSED_DATABASE_NAME).exists():
                with contextlib.suppress(OSError):
                    if replaced.exists() and not self.database_dir.exists():
                        replaced.rename(self.database_dir)
                    if not replaced.exists():
                        ready.rename(staging)
            errors.append(
                f"the composition was built but could not be put in place ({path}: {reason})"
                + ("; the next build finishes it" if ready.exists() else "; nothing was changed")
            )
            return
        try:
            clear_staging(self.output_dir)
        except OSError as exc:
            path, reason = self._log_cleanup_failure(exc, None)
            warnings.append(
                f"the replaced composition at {staging} could not be removed ({path}: {reason}); "
                "the next build removes it"
            )

    def _remove_build_artefacts(self) -> None:
        """Delete the composed database and manifest (and nothing else)."""
        remove_database_dir(self.database_dir)
        manifest = self.output_dir / COMPOSITION_MANIFEST_FILENAME
        if manifest.exists():
            manifest.unlink()

    @property
    def _snapshot_dir(self) -> Path:
        """Pre-build copy of the build artefacts an upsert build may restore."""
        return snapshot_dir(self.output_dir)

    @property
    def _partial_snapshot_dir(self) -> Path:
        """Where the pre-build copy is written before it is renamed into place."""
        return self.output_dir / f".{COMPOSED_DATABASE_NAME}.pre-build.partial"

    def _snapshot_build_artefacts(self) -> Path | None:
        """Copy the existing database and manifest aside; None when there is none.

        The copy is written to a side folder and renamed into place only when
        complete, so a ``.pre-build`` folder is always a whole copy and the
        database is never touched before one exists. A copy that fails or is
        interrupted is removed and the exception raised.
        """
        partial = self._partial_snapshot_dir
        if partial.exists():
            shutil.rmtree(partial)
        if not self.database_dir.exists():
            return None
        try:
            shutil.copytree(self.database_dir, partial / "database")
            manifest = self.output_dir / COMPOSITION_MANIFEST_FILENAME
            if manifest.exists():
                shutil.copy2(manifest, partial / COMPOSITION_MANIFEST_FILENAME)
        except BaseException:
            shutil.rmtree(partial, ignore_errors=True)
            raise
        partial.rename(self._snapshot_dir)
        return self._snapshot_dir

    def _restore_interrupted_build(self) -> bool:
        """Put back the composition a killed build had copied aside; True when it did.

        A ``.pre-build`` copy that is still there when a build starts means
        the build that made it never finished: the live database is its
        partial output and the copy is the last good composition. It is
        restored, never dropped. A ``.partial`` copy never finished, and the
        database was not touched before it would have, so it is only removed.
        """
        if self._partial_snapshot_dir.exists():
            shutil.rmtree(self._partial_snapshot_dir)
        if not self._snapshot_dir.exists():
            return False
        logger.warning("merger_restoring_interrupted_build", snapshot=str(self._snapshot_dir))
        self._discard_failed_build(self._snapshot_dir)
        return True

    def _discard_failed_build(self, snapshot: Path | None) -> None:
        """Remove a failed build's output, restoring the pre-build composition."""
        if snapshot is None:
            if self._build_dir == self.database_dir:
                self._remove_build_artefacts()  # an upsert build that found no composition
            else:
                clear_staging(self.output_dir)
            return
        saved_database = snapshot / "database"
        # Absent only when a restore was itself interrupted after putting the
        # database back; the live one is then the restored copy.
        if saved_database.exists():
            self._remove_build_artefacts()
            shutil.move(saved_database, self.database_dir)
        manifest = snapshot / COMPOSITION_MANIFEST_FILENAME
        if manifest.exists():
            shutil.move(manifest, self.output_dir / COMPOSITION_MANIFEST_FILENAME)
        self._drop_snapshot()
        logger.info("merger_restored_pre_build_composition", database=str(self.database_dir))

    def _discard_after_failure(self, snapshot: Path | None, errors: list[str]) -> None:
        """Discard a failed build; a cleanup failure is reported, never raised over it.

        Called only once the build has already failed. A read-only folder (or any
        other ``OSError`` while removing the half-built database or putting the
        pre-build copy back) used to escape ``merge()`` as a second traceback whose
        last line, ``PermissionError: ...``, was all a caller keeping the tail of
        the output saw: the build's own error was lost. The cleanup failure is
        logged and added after the build's errors, so the first error still names
        the real cause.
        """
        try:
            self._discard_failed_build(snapshot)
        except OSError as exc:
            path, reason = self._log_cleanup_failure(exc, snapshot)
            if snapshot is None:
                errors.append(f"could not remove the half-built database at {path}: {reason}")
            elif (snapshot / "database").exists():
                errors.append(
                    f"could not put back the composition from before the build ({path}: "
                    f"{reason}); its copy is kept at {snapshot} and the next build restores it"
                )
            elif (snapshot / COMPOSITION_MANIFEST_FILENAME).exists():
                errors.append(
                    f"the database from before the build was put back, but not its manifest "
                    f"({path}: {reason}); it is kept at {snapshot} and the next build puts it "
                    "back"
                )
            else:
                errors.append(
                    f"the composition from before the build was put back, but its copy at "
                    f"{snapshot} could not be removed ({path}: {reason})"
                )

    def _log_cleanup_failure(self, exc: OSError, snapshot: Path | None) -> tuple[str, str]:
        """Log a cleanup ``OSError`` and return its path and plain reason for the message."""
        path = str(exc.filename or self.database_dir)
        reason = os.strerror(exc.errno).lower() if exc.errno else str(exc)
        logger.warning(
            "merger_cleanup_failed",
            path=path,
            errno=exc.errno,
            snapshot=str(snapshot) if snapshot is not None else None,
        )
        return path, reason

    def _retire_snapshot(self, warnings: list[str]) -> None:
        """Drop the pre-build copy of a build that succeeded; a failure is only a warning.

        A ``.pre-build`` folder left behind reads as an interrupted build, and the
        next build would restore it over this good one. So it first takes the
        partial copy's name, in one rename: from then on it is never restored, only
        removed.
        """
        if not self._snapshot_dir.exists():
            return
        self._snapshot_dir.rename(self._partial_snapshot_dir)
        try:
            shutil.rmtree(self._partial_snapshot_dir)
        except OSError as exc:
            path, reason = self._log_cleanup_failure(exc, self._partial_snapshot_dir)
            warnings.append(
                f"the copy of the previous composition at {self._partial_snapshot_dir} could "
                f"not be removed ({path}: {reason}); it is not used any more, so delete it by hand"
            )

    def _drop_snapshot(self) -> None:
        """Delete the pre-build copy, if any."""
        if self._snapshot_dir.exists():
            shutil.rmtree(self._snapshot_dir)

    # ------------------------------------------------------------------
    # Per-package import
    # ------------------------------------------------------------------

    async def _merge_package(self, engine: Any, pkg: ResolvedPackage) -> dict[str, Any]:
        """Import one package into the composed database.

        Returns:
            Per-package counts plus the importer's warnings.

        Raises:
            MergerError: If the package cannot be read or fails validation.
        """
        from chaoscypher_core.services.package.importer import CcxImporter, ImportOptions

        data = await asyncio.to_thread(self._package_bytes, pkg)

        importer = CcxImporter(
            graph_repository=engine.graph_repository,
            sources_repository=engine.storage_adapter,
            settings=engine.settings,
        )
        options = ImportOptions(
            import_sources=True,
            database_name=COMPOSED_DATABASE_NAME,
        )
        stats = await importer.import_from_bytes(data, options)
        if stats.errors:
            raise MergerError("; ".join(stats.errors), package=pkg.name)

        self._import_stats.append(stats)
        return {
            "entities": stats.nodes_imported,
            "relationships": stats.edges_imported,
            "sources": stats.sources_imported,
            "citations": stats.citations_imported,
            "warnings": list(stats.warnings),
        }

    @staticmethod
    def _package_bytes(pkg: ResolvedPackage) -> bytes:
        """Return the package as ``.ccx`` archive bytes.

        A package that came from an archive is read back from it. A package
        given as a directory (an extracted tree) is packed into an in-memory
        archive in the CCX container layout: ``mimetype`` first and stored
        uncompressed, everything else deflated.

        Raises:
            MergerError: If neither the archive nor the directory exists.
        """
        if pkg.archive_path is not None and pkg.archive_path.is_file():
            return pkg.archive_path.read_bytes()
        if pkg.path.is_file():
            return pkg.path.read_bytes()
        if not pkg.path.is_dir():
            msg = f"Package path not found: {pkg.path}"
            raise MergerError(msg, package=pkg.name)

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            mimetype = pkg.path / "mimetype"
            if mimetype.is_file():
                archive.writestr(
                    "mimetype", mimetype.read_bytes(), compress_type=zipfile.ZIP_STORED
                )
            for member in sorted(p for p in pkg.path.rglob("*") if p.is_file()):
                relative = member.relative_to(pkg.path).as_posix()
                if relative == "mimetype":
                    continue
                archive.write(member, relative, compress_type=zipfile.ZIP_DEFLATED)
        return buffer.getvalue()

    # ------------------------------------------------------------------
    # Post-merge: search indexing + composition manifest
    # ------------------------------------------------------------------

    async def _index_for_search(self, engine: Any, warnings: list[str]) -> None:
        """Embed and vector-index everything that was imported (best-effort)."""
        from chaoscypher_core.operations.importing.imported_source_handler import (
            index_imported_package,
        )

        source_ids: list[str] = []
        node_ids: list[str] = []
        for stats in self._import_stats:
            source_ids.extend(stats.imported_source_ids)
            node_ids.extend(stats.imported_node_ids)
        if not source_ids and not node_ids:
            return
        try:
            await index_imported_package(
                imported_source_ids=source_ids,
                imported_node_ids=node_ids,
                storage_adapter=engine.storage_adapter,
                graph_repository=engine.graph_repository,
                indexing_service=engine.indexing_service,
                search_repository=engine.search_repository,
                database_name=COMPOSED_DATABASE_NAME,
            )
        except Exception as e:
            # The knowledge is in the database and FTS keyword search works
            # without vectors; a missing embedding model must not fail the build.
            described = describe_database_error(
                e, db_path=self.build_file, step="indexing the composed database for search"
            )
            warnings.append(f"search indexing skipped: {described or e}")
            logger.warning("merger_index_skipped", error=str(e))

    def _write_composition_manifest(
        self,
        package_records: list[dict[str, Any]],
        total_entities: int,
        total_relationships: int,
    ) -> None:
        """Record what was composed, for `compose` tooling and for humans."""
        payload = {
            "strategy": self.strategy.value,
            "database": str(self.database_dir),
            "composed_at": datetime.now(UTC).isoformat(),
            "total_entities": total_entities,
            "total_relationships": total_relationships,
            "packages": package_records,
        }
        staged = self._build_dir != self.database_dir
        folder = staging_dir(self.output_dir) if staged else self.output_dir
        (folder / COMPOSITION_MANIFEST_FILENAME).write_text(
            json.dumps(payload, indent=2), encoding="utf-8"
        )


__all__ = [
    "COMPOSED_DATABASE_NAME",
    "COMPOSITION_MANIFEST_FILENAME",
    "MergerError",
    "NamespaceMerger",
    "composition_is_complete",
    "finish_swap",
    "ready_dir",
    "snapshot_dir",
    "staging_dir",
    "unmarked_database",
]

"""Harvest a repository and ingest it into its targets, in resumable stages.

Every run (``init`` is a full harvest, ``update`` asks the OAI-PMH endpoint only
for datasets changed since the previous run) goes through these stages, which
are recorded in the run's ``run.json``:

1. ``identifiers``  list the PIDs with OAI-PMH into the run's identifiers.txt
2. ``harvest``      export the metadata of those PIDs into the run's metadata/
3. ``merge``        move the files into the repository's metadata/ (replacing
                    older versions) and add the PIDs to its identifiers.txt
4. ``ingest:<target>`` ingest the run's files into MongoDB and/or Elasticsearch

A run that stops, fails or is interrupted is resumed by the next ``init`` or
``update``: finished stages are skipped, and the harvest skips datasets that
were already exported.
"""

import gzip
import os
import shutil
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from harvesting import dv_export_api, oai_pmh

from . import targets
from .config import Config, Repository
from .layout import (
    OAI_TIMESTAMP,
    STAGE_HARVEST,
    STAGE_IDENTIFIERS,
    STAGE_MERGE,
    RepositoryDir,
    Run,
    read_identifiers,
    write_text_atomic,
)

PROGRESS_EVERY = 100


class WorkflowError(Exception):
    """A stage failed; running the command again resumes the run."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Workflow:
    def __init__(
        self,
        config: Config,
        repository: Repository,
        clock: Callable[[], datetime] = utcnow,
        log: Callable[[str], None] = print,
    ):
        self.config = config
        self.repository = repository
        self.layout = RepositoryDir(config.repository_dir(repository), repository.format)
        self.clock = clock
        self._log = log

    def log(self, message: str) -> None:
        self._log(f"[{self.repository.name}] {message}")

    # Commands

    def init(self, force: bool = False, accept_failures: bool = False) -> Run:
        """Harvest all datasets. Resumes an unfinished run."""
        if self.layout.last_complete_run() and not force:
            raise WorkflowError("already initialized; use update, or init --force for a new full harvest")
        run = self.layout.unfinished_run()
        if run:
            self.log(f"resuming run {run.directory.name}")
        else:
            run = self.layout.new_run(self.clock(), None)
            self.log(f"starting full harvest {run.directory.name}")
        return self._execute(run, accept_failures)

    def update(self, accept_failures: bool = False) -> Run:
        """Harvest the datasets changed since the previous run. Resumes an unfinished run."""
        run = self.layout.unfinished_run()
        if run:
            self.log(f"resuming run {run.directory.name}")
        else:
            last = self.layout.last_complete_run()
            if not last:
                raise WorkflowError("not initialized yet; run init first")
            overlap = timedelta(minutes=self.repository.overlap_minutes)
            run = self.layout.new_run(self.clock(), last.state.started - overlap)
            self.log(f"starting update {run.directory.name} (changes since {_oai_date(run.state.from_date)})")
        return self._execute(run, accept_failures)

    def ingest(self, target_names: list[str] | None = None, accept_failures: bool = False) -> None:
        """Ingest every dataset in the repository's metadata/ into the targets again."""
        files = self.layout.dataset_files(read_identifiers(self.layout.identifiers_file))
        if not files:
            raise WorkflowError("no harvested datasets; run init first")
        for name in target_names or self.repository.targets:
            self._ingest_target(name, files, accept_failures)

    def status(self) -> dict:
        last = self.layout.last_complete_run()
        unfinished = self.layout.unfinished_run()
        return {
            "name": self.repository.name,
            "datasets": len(read_identifiers(self.layout.identifiers_file)),
            "last_complete_run": last.directory.name if last else None,
            "unfinished_run": unfinished.directory.name if unfinished else None,
            "unfinished_stages_done": unfinished.state.stages if unfinished else None,
            "targets": self.repository.targets,
        }

    # Stages

    def _execute(self, run: Run, accept_failures: bool) -> Run:
        stages: list[tuple[str, Callable[[], None]]] = [
            (STAGE_IDENTIFIERS, lambda: self._identifiers(run)),
            (STAGE_HARVEST, lambda: self._harvest(run, accept_failures)),
            (STAGE_MERGE, lambda: self._merge(run)),
        ]
        for name in self.repository.targets:
            stages.append((f"ingest:{name}", lambda name=name: self._ingest_run(run, name, accept_failures)))
        for stage, action in stages:
            if run.is_done(stage):
                continue
            action()
            run.mark_done(stage)
        run.state.complete = True
        run.save()
        self.log(f"run {run.directory.name} complete")
        return run

    def _identifiers(self, run: Run) -> None:
        part = run.identifiers_file.with_name("identifiers.txt.part")
        try:
            count = oai_pmh.retrieve_identifiers(
                self.repository.oai_url,
                output_file=str(part),
                from_date=_oai_date(run.state.from_date),
                oai_set=self.repository.oai_set,
            )
        except (oai_pmh.OAIError, requests.RequestException) as e:
            raise WorkflowError(f"listing identifiers failed: {e}") from e
        os.replace(part, run.identifiers_file)
        self.log(f"{count} identifiers")

    def _harvest(self, run: Run, accept_failures: bool) -> None:
        total = dv_export_api.count_pids(str(run.identifiers_file))
        seen = 0

        def progress(pid, error):
            nonlocal seen
            seen += 1
            if seen % PROGRESS_EVERY == 0:
                self.log(f"harvested {seen}/{total}")

        try:
            failures = dv_export_api.export_dataset_metadata_for_pids(
                self.repository.url,
                str(run.identifiers_file),
                run.state.format,
                str(run.metadata_dir),
                quiet=True,
                after_pid=progress,
                delay=self.repository.delay,
                skip_existing=True,
            )
        except OSError as e:
            raise WorkflowError(f"harvesting failed: {e}") from e
        run.state.failures = [{"pid": pid, "error": str(error)} for pid, error in failures]
        run.save()
        if failures and not accept_failures:
            raise WorkflowError(
                f"{len(failures)} of {total} datasets failed to export (see {run.directory / 'run.json'}); "
                "run again to retry them, or use --accept-failures to continue without them"
            )
        self.log(f"harvested {total - len(failures)} of {total} datasets")

    def _merge(self, run: Run) -> None:
        destination = self.layout.metadata_dir
        destination.mkdir(parents=True, exist_ok=True)
        moved = 0
        for source in sorted(run.metadata_dir.iterdir()):
            if source.name.endswith(".part"):  # an interrupted download
                source.unlink()
                continue
            target = destination / source.name
            if target.exists() and self.repository.keep_replaced:
                self._archive(target, run)
            os.replace(source, target)
            moved += 1
        # PIDs that could not be exported have no file, and are not added
        available = {pid for pid in read_identifiers(run.identifiers_file) if self.layout.dataset_files([pid])}
        known = set(read_identifiers(self.layout.identifiers_file))
        write_text_atomic(self.layout.identifiers_file, "".join(f"{pid}\n" for pid in sorted(known | available)))
        self.log(f"merged {moved} files; {len(known | available)} datasets in total")

    @staticmethod
    def _archive(path: Path, run: Run) -> None:
        run.replaced_dir.mkdir(exist_ok=True)
        with path.open("rb") as source, gzip.open(run.replaced_dir / (path.name + ".gz"), "wb") as archive:
            shutil.copyfileobj(source, archive)

    def _ingest_run(self, run: Run, target: str, accept_failures: bool) -> None:
        files = self.layout.dataset_files(read_identifiers(run.identifiers_file))
        self._ingest_target(target, files, accept_failures)

    def _ingest_target(self, name: str, files: list[Path], accept_failures: bool) -> None:
        if not files:
            self.log(f"{name}: nothing to ingest")
            return
        settings = getattr(self.config, name)
        try:
            result = targets.INGESTERS[name](settings, self.repository, self.layout.metadata_dir, files)
        except Exception as e:  # connection problems of any client library
            raise WorkflowError(f"{name}: ingesting failed: {e}") from e
        for message in result.messages:
            self.log(f"{name}: {message}")
        self.log(f"{name}: ingested {result.ingested}, failed {result.failed}")
        if result.failed and not accept_failures:
            raise WorkflowError(f"{name}: {result.failed} failures; run again to retry, or use --accept-failures")


def _oai_date(moment: datetime | None) -> str | None:
    return moment.strftime(OAI_TIMESTAMP) if moment else None

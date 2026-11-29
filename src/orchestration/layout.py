"""Directory layout of a harvested repository, and the state of its runs.

    <data_dir>/repositories/<name>/
        identifiers.txt            PIDs of all datasets in metadata/
        metadata/                  the latest metadata file of every dataset
        runs/<format>_<timestamp>/
            run.json               state of the run, see RunState
            identifiers.txt        PIDs harvested (or updated) in this run
            metadata/              files of this run, until they are merged
            replaced/              replaced files, gzipped (option keep_replaced)
"""

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from harvesting.dv_export_api import find_existing_export

DIR_TIMESTAMP = "%Y%m%dT%H%M%SZ"
OAI_TIMESTAMP = "%Y-%m-%dT%H:%M:%SZ"

STAGE_IDENTIFIERS = "identifiers"
STAGE_HARVEST = "harvest"
STAGE_MERGE = "merge"


def write_text_atomic(path: Path, text: str) -> None:
    """Write ``path`` so an interrupted write never leaves a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(text, encoding="utf-8")
    os.replace(part, path)


def read_identifiers(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@dataclass
class RunState:
    """What is persisted in run.json, so an interrupted run can be resumed."""

    format: str
    started: datetime  # UTC; the next update asks the server for changes since this moment
    from_date: datetime | None  # None for a full harvest
    stages: list[str] = field(default_factory=list)  # stages that are done
    failures: list[dict[str, str]] = field(default_factory=list)  # accepted failures
    complete: bool = False

    def to_json(self) -> str:
        return json.dumps(
            {
                "format": self.format,
                "started": self.started.strftime(OAI_TIMESTAMP),
                "from": self.from_date.strftime(OAI_TIMESTAMP) if self.from_date else None,
                "stages": self.stages,
                "failures": self.failures,
                "complete": self.complete,
            },
            indent=2,
        )

    @classmethod
    def from_json(cls, text: str) -> "RunState":
        data = json.loads(text)
        return cls(
            format=data["format"],
            started=_parse(data["started"]),
            from_date=_parse(data["from"]) if data.get("from") else None,
            stages=data.get("stages", []),
            failures=data.get("failures", []),
            complete=data.get("complete", False),
        )


def _parse(value: str) -> datetime:
    return datetime.strptime(value, OAI_TIMESTAMP).replace(tzinfo=timezone.utc)


class Run:
    def __init__(self, directory: Path, state: RunState):
        self.directory = directory
        self.state = state

    @property
    def identifiers_file(self) -> Path:
        return self.directory / "identifiers.txt"

    @property
    def metadata_dir(self) -> Path:
        return self.directory / "metadata"

    @property
    def replaced_dir(self) -> Path:
        return self.directory / "replaced"

    def is_done(self, stage: str) -> bool:
        return stage in self.state.stages

    def mark_done(self, stage: str) -> None:
        if stage not in self.state.stages:
            self.state.stages.append(stage)
        self.save()

    def save(self) -> None:
        write_text_atomic(self.directory / "run.json", self.state.to_json())


class RepositoryDir:
    """Paths and runs of one repository below the data directory."""

    def __init__(self, directory: Path, format: str):
        self.directory = directory
        self.format = format

    @property
    def identifiers_file(self) -> Path:
        return self.directory / "identifiers.txt"

    @property
    def metadata_dir(self) -> Path:
        return self.directory / "metadata"

    @property
    def runs_dir(self) -> Path:
        return self.directory / "runs"

    def runs(self) -> list[Run]:
        """All runs of this format, oldest first."""
        runs = []
        for state_file in sorted(self.runs_dir.glob(f"{self.format}_*/run.json")):
            runs.append(Run(state_file.parent, RunState.from_json(state_file.read_text("utf-8"))))
        return runs

    def unfinished_run(self) -> Run | None:
        unfinished = [run for run in self.runs() if not run.state.complete]
        return unfinished[-1] if unfinished else None

    def last_complete_run(self) -> Run | None:
        complete = [run for run in self.runs() if run.state.complete]
        return complete[-1] if complete else None

    def new_run(self, started: datetime, from_date: datetime | None) -> Run:
        started = started.astimezone(timezone.utc).replace(microsecond=0)
        directory = self.runs_dir / f"{self.format}_{started.strftime(DIR_TIMESTAMP)}"
        run = Run(directory, RunState(self.format, started, from_date))
        run.metadata_dir.mkdir(parents=True, exist_ok=True)
        run.save()
        return run

    def dataset_files(self, identifiers: list[str]) -> list[Path]:
        """The files in metadata/ of the given PIDs; PIDs without a file are left out."""
        files = []
        for pid in identifiers:
            path = find_existing_export(str(self.metadata_dir), pid, self.format)
            if path:
                files.append(Path(path))
        return files

"""Ingest JSON files from a directory into an Elasticsearch index."""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from elasticsearch import Elasticsearch, helpers

from .dataverse import DEFAULT_NESTED_LIMIT, INDEX_MAPPING, normalize_dataverse


@dataclass
class IngestResult:
    files_found: int = 0
    files_failed: int = 0
    documents_indexed: int = 0
    documents_failed: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def find_json_files(directory: Path, recursive: bool = False) -> list[Path]:
    """Return the sorted .json files in a directory."""
    pattern = "**/*.json" if recursive else "*.json"
    return sorted(p for p in directory.glob(pattern) if p.is_file())


def load_documents(path: Path, root: Path) -> list[tuple[str, dict[str, Any]]]:
    """Load a JSON file as (doc_id, document) pairs.

    A top-level object gives one document with the relative path as id.
    A top-level array of objects gives one document per element, with ids
    of the form ``<relative path>#<index>``. Ids are deterministic, so
    re-ingesting a file overwrites its documents instead of duplicating them.
    """
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    rel = path.relative_to(root).as_posix()
    if isinstance(data, dict):
        return [(rel, data)]
    if isinstance(data, list) and all(isinstance(d, dict) for d in data):
        return [(f"{rel}#{i}", d) for i, d in enumerate(data)]
    raise ValueError("top level must be a JSON object or an array of objects")


def _actions(
    files: list[Path],
    root: Path,
    index: str,
    result: IngestResult,
    normalize: bool,
) -> Iterator[dict[str, Any]]:
    for path in files:
        try:
            docs = load_documents(path, root)
        except (OSError, ValueError) as e:  # JSONDecodeError is a ValueError
            result.files_failed += 1
            result.errors.append(f"{path}: {e}")
            continue
        for doc_id, doc in docs:
            if normalize:
                warnings: list[str] = []
                doc = normalize_dataverse(doc, warnings)
                result.warnings += [f"{doc_id}: {w}" for w in warnings]
            yield {"_index": index, "_id": doc_id, "_source": doc}


def prepare_index(
    client: Elasticsearch,
    index: str,
    recreate: bool = False,
    dataverse: bool = True,
    nested_limit: int = DEFAULT_NESTED_LIMIT,
) -> bool:
    """Create ``index``, with the Dataverse mapping if ``dataverse`` is set.

    An existing index is kept as is unless ``recreate`` is set, except that its
    nested objects limit is raised to ``nested_limit`` for Dataverse ingests,
    so datasets with many files fit. Returns True if the index was created.
    """
    exists = client.indices.exists(index=index).body
    settings = {"index.mapping.nested_objects.limit": nested_limit}
    if exists and not recreate:
        if dataverse:
            client.indices.put_settings(index=index, settings=settings)
        return False
    if exists:
        client.indices.delete(index=index)
    if dataverse:
        client.indices.create(index=index, mappings=INDEX_MAPPING, settings=settings)
    else:
        client.indices.create(index=index)
    return True


def ingest_directory(
    client: Elasticsearch,
    directory: Path,
    index: str,
    recursive: bool = False,
    batch_size: int = 500,
    normalize: bool = True,
    recreate: bool = False,
    nested_limit: int = DEFAULT_NESTED_LIMIT,
    files: list[Path] | None = None,
) -> IngestResult:
    """Index every JSON file in ``directory`` into ``index``.

    ``files`` limits the ingest to those files (default: all files found in
    ``directory``); document ids stay relative to ``directory``.

    With ``normalize``, Dataverse metadata is flattened and a new index gets
    the Dataverse mapping (see :mod:`ingesting.elastic.dataverse`).
    """
    if normalize or recreate:
        prepare_index(client, index, recreate, normalize, nested_limit)
    if files is None:
        files = find_json_files(directory, recursive)
    result = IngestResult(files_found=len(files))
    actions = _actions(files, directory, index, result, normalize)
    for ok, item in helpers.streaming_bulk(
        client,
        actions,
        chunk_size=batch_size,
        raise_on_error=False,
        raise_on_exception=False,
    ):
        if ok:
            result.documents_indexed += 1
        else:
            result.documents_failed += 1
            result.errors.append(str(item))
    return result

"""Ingest JSON files from a directory into an Elasticsearch index."""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from elasticsearch import Elasticsearch, helpers


@dataclass
class IngestResult:
    files_found: int = 0
    files_failed: int = 0
    documents_indexed: int = 0
    documents_failed: int = 0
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


def _unwrap_field(field: dict[str, Any]) -> Any:
    value = field.get("value")
    if field.get("typeClass") != "compound":
        return value
    if isinstance(value, list):
        return [_unwrap_compound(v) for v in value]
    return _unwrap_compound(value)


def _unwrap_compound(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    return {k: _unwrap_field(v) if isinstance(v, dict) else v for k, v in value.items()}


def normalize_dataverse(doc: dict[str, Any]) -> dict[str, Any]:
    """Flatten Dataverse metadata blocks to ``{block: {typeName: value}}``.

    In Dataverse JSON a field's ``value`` is a string, list or object
    depending on the field, which makes Elasticsearch reject documents with
    mapping conflicts. Unwrapping the ``{typeName, typeClass, value}`` wrappers
    gives each field a stable name and type. Other documents are returned as is.
    """
    version = doc.get("datasetVersion")
    blocks = version.get("metadataBlocks") if isinstance(version, dict) else None
    if not isinstance(blocks, dict):
        return doc
    flat = {}
    for name, block in blocks.items():
        fields = block.get("fields") if isinstance(block, dict) else None
        if not isinstance(fields, list):
            return doc
        flat[name] = {f["typeName"]: _unwrap_field(f) for f in fields}
    return {**doc, "datasetVersion": {**version, "metadataBlocks": flat}}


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
                doc = normalize_dataverse(doc)
            yield {"_index": index, "_id": doc_id, "_source": doc}


def ingest_directory(
    client: Elasticsearch,
    directory: Path,
    index: str,
    recursive: bool = False,
    batch_size: int = 500,
    normalize: bool = True,
) -> IngestResult:
    """Index every JSON file in ``directory`` into ``index``."""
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

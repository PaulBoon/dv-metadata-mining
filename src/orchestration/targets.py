"""Loading harvested metadata files into the configured targets.

Both loaders replace what is already stored for a file (documents of the same
file in MongoDB, the same document id in Elasticsearch), so loading the same
files again is safe.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

from .config import ElasticTarget, MongoTarget, Repository


@dataclass
class LoadResult:
    loaded: int = 0
    failed: int = 0
    messages: list[str] = field(default_factory=list)


def load_mongo(target: MongoTarget, repository: Repository, metadata_dir: Path, files: list[Path]) -> LoadResult:
    from pymongo import MongoClient

    from ingesting.mongo import json_to_mongo

    client = MongoClient(target.uri)
    try:
        collection = client[target.database][repository.collection]
        inserted, bad_files, skipped = json_to_mongo.load(str(metadata_dir), collection, files=files, replace=True)
    finally:
        client.close()
    messages = []
    if bad_files or skipped:
        messages.append(f"{bad_files} files failed to parse, {skipped} documents skipped (see stderr)")
    return LoadResult(inserted, bad_files + skipped, messages)


def load_elastic(target: ElasticTarget, repository: Repository, metadata_dir: Path, files: list[Path]) -> LoadResult:
    from elasticsearch import Elasticsearch

    from ingesting.elastic.ingest import ingest_directory

    api_key = os.environ.get(target.api_key_env) if target.api_key_env else None
    client = Elasticsearch(target.url, api_key=api_key)
    try:
        result = ingest_directory(client, metadata_dir, repository.index, files=files)
    finally:
        client.close()
    messages = [f"warning: {w}" for w in result.warnings] + [f"error: {e}" for e in result.errors]
    return LoadResult(result.documents_indexed, result.files_failed + result.documents_failed, messages)


LOADERS = {"mongo": load_mongo, "elastic": load_elastic}

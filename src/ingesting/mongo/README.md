# MongoDB ingest

Loads JSON files from a directory into a MongoDB collection and gives a first
look at their structure, for exploring metadata before designing an index.
Part of [dv-metadata-mining](../../../README.md). For searching the metadata
see the [Elasticsearch ingest](../elastic/README.md).

## Setup

Run these from the repository root:

```bash
uv sync      # installs the "mongo" dependency group (pymongo)
docker compose -f src/ingesting/mongo/docker-compose.yml up -d
```

MongoDB 8 listens on `127.0.0.1:27017` only, without authentication; this is for
local use. Data is kept in a named volume. The compose file sets the project
name `json-metadata`, so the volume is `json-metadata_mongodb_data` regardless of
the directory it is run from. The database is `json_inspect`.

## Usage

```bash
uv run json-to-mongo [--collection-name NAME] load ./data
uv run json-to-mongo [--collection-name NAME] inspect
uv run json-to-mongo [--collection-name NAME] find '{"datasetVersion.versionState": "RELEASED"}'
```

The collection name defaults to `docs`. Use a collection per repository to keep
them apart, for example:

```bash
uv run json-to-mongo --collection-name ssh load ./exports/metadata_ssh.datastations.nl
```

- `load` reads `.json` (an object or an array of objects) and `.jsonl` files
  from the directory and its subdirectories, in batches of 1000. Every document
  gets a `_source_file` field with its path relative to the directory.
- Files that are not valid JSON, and documents that exceed MongoDB's 16 MB
  limit or cannot be encoded as BSON, are skipped and reported on stderr; the
  summary counts them.
- `inspect` prints the number of documents and source files, and for every
  top-level field its BSON type and how often it occurs; useful to find fields
  whose type varies between documents.
- `find` prints the first 5 documents matching a JSON query.

Loading is not idempotent: running `load` twice inserts the documents twice.

## Tests

```bash
uv run pytest tests/ingesting/mongo
```

The tests use a fake collection, so no MongoDB is needed.

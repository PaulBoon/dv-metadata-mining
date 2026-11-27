# dv-metadata-mining

Command line tool that ingests all JSON files from a directory into an
Elasticsearch index.

## Requirements

- [uv](https://docs.astral.sh/uv/) (manages Python ≥ 3.11 and dependencies)
- Docker with Compose (for the local Elasticsearch)

## Setup

```bash
uv sync
docker compose up -d      # Elasticsearch 9 on http://localhost:9200
```

Wait until the service is healthy (`docker compose ps`). Security is disabled
in `docker-compose.yml`; this is for local development only. Data is kept in
the `esdata` volume (`docker compose down -v` removes it).

## Usage

```bash
uv run dv-metadata-mining ingest DIRECTORY --index my-index [options]
```

| Option | Description |
| --- | --- |
| `-i, --index` | Target index (required; created automatically with dynamic mapping) |
| `--url` | Elasticsearch URL, default `http://localhost:9200` (env `ELASTICSEARCH_URL`) |
| `--api-key` | API key for secured clusters (env `ELASTICSEARCH_API_KEY`) |
| `-r, --recursive` | Also ingest `.json` files in subdirectories |
| `--normalize / --raw` | Flatten Dataverse metadata blocks (default) or index documents unchanged |
| `--batch-size` | Documents per bulk request, default 500 |

Example:

```bash
uv run dv-metadata-mining ingest ./metadata -i dataverse -r
curl 'localhost:9200/dataverse/_search?q=title:foo&pretty'
```

Also runnable as `uv run python -m dv_metadata_mining ingest ...`.

### Behaviour

- Only files ending in `.json` are read.
- A file holding a JSON object becomes one document; a file holding an array
  of objects becomes one document per element.
- Document ids are deterministic (`relative/path.json`, or
  `relative/path.json#<index>` for arrays), so re-running the ingest updates
  documents rather than duplicating them.
- Dataverse dataset exports are normalized by default: the
  `{typeName, typeClass, value}` wrappers in `datasetVersion.metadataBlocks`
  are unwrapped, so a field becomes e.g.
  `datasetVersion.metadataBlocks.citation.title` and compound fields become
  objects (`author: [{authorName: ...}]`). Without this, Elasticsearch rejects
  the documents because `value` is a string in some fields and an object in
  others. Use `--raw` to disable. If an index was already created from
  un-normalized documents, delete it first (`curl -XDELETE localhost:9200/<index>`).
- Invalid files are reported on stderr and skipped; the rest is still ingested.
- Exit code is `1` if any file or document failed, `0` otherwise, `2` for
  usage errors.

## Development

```bash
uv run pytest
```

Tests mock the Elasticsearch bulk API, so no running server is needed.

Layout:

- `src/dv_metadata_mining/ingest.py` – file discovery, loading and bulk indexing
- `src/dv_metadata_mining/cli.py` – click command line interface
- `tests/` – pytest tests

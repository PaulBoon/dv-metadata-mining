# dv-metadata-mining

Tools for mining [Dataverse](https://dataverse.org) metadata: harvest metadata
from repositories, then load the JSON into MongoDB (to explore it) or
Elasticsearch (to search it).

```
harvesting ──► JSON/XML files ──► ingesting/mongo     explore the structure
                              └─► ingesting/elastic   search, filter, map
```

| Component | Purpose | Commands | Docs |
| --- | --- | --- | --- |
| [`src/harvesting`](src/harvesting) | Download metadata with the Dataverse export API or OAI-PMH | `dv-export-api`, `oai-pmh` | [README](src/harvesting/README.md) |
| [`src/ingesting/elastic`](src/ingesting/elastic) | Index JSON files in Elasticsearch, with Dataverse normalization, geo fields and a Kibana | `dv-metadata-mining` | [README](src/ingesting/elastic/README.md) |
| [`src/ingesting/mongo`](src/ingesting/mongo) | Load JSON files into MongoDB and inspect their fields | `json-to-mongo` | [README](src/ingesting/mongo/README.md) |

## Requirements

- [uv](https://docs.astral.sh/uv/) (manages Python ≥ 3.11 and dependencies)
- Docker with Compose, for the local Elasticsearch/Kibana and MongoDB

## Setup

```bash
uv sync
```

This installs the dependencies of every component, as dependency groups in
[`pyproject.toml`](pyproject.toml). To install only one, for example the
harvesting tools:

```bash
uv sync --no-default-groups --group harvesting
```

Each ingest has its own `docker-compose.yml` next to its code; see its README
for how to start it.

## Example

```bash
uv run dv-export-api https://demo.dataverse.org -f pids.txt --parent-dir ./exports --skip-existing
docker compose -f src/ingesting/elastic/docker-compose.yml up -d
uv run dv-metadata-mining ingest ./exports/metadata_demo.dataverse.org -i demo -r
```

Then browse the index at http://localhost:5601 (Kibana).

## Development

```bash
uv run pytest
```

All tests run without network, Elasticsearch or MongoDB. The tests mirror the
layout of `src/`:

```
src/
  harvesting/            dv_export_api.py, oai_pmh.py and their *_cli.py
  ingesting/
    elastic/             ingest.py, ingest_cli.py, dataverse.py, docker-compose.yml
    mongo/               json_to_mongo.py, docker-compose.yml
tests/
  harvesting/
  ingesting/elastic/
  ingesting/mongo/
```

Modules have plain Python names (underscores), so they can be imported:
`from harvesting import oai_pmh`, `from ingesting.elastic import ingest`.

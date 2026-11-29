# Harvesting

Command line tools that download metadata from repositories into local files,
which can then be ingested with the tools in [`ingesting`](../ingesting). Part
of [dv-metadata-mining](../../README.md).

Setup (from the repository root): `uv sync`, which installs the `harvesting`
dependency group (`requests`, `rich`, `rich-argparse`).

## dv-export-api

Exports dataset metadata from a Dataverse repository with the metadata export
API. Unlike OAI-PMH this includes the `dataverse_json` exporter, which
contains all metadata fields of a dataset; the output of that exporter is what
the [Elasticsearch ingest](../ingesting/elastic/README.md) is made for.

```bash
# one dataset
uv run dv-export-api https://demo.dataverse.org -p doi:10.70122/FK2/XXXXXX

# many datasets, one persistent id per line, resumable
uv run dv-export-api https://demo.dataverse.org -f pids.txt \
  --parent-dir ./exports --delay 1 --skip-existing
```

| Option | Description |
| --- | --- |
| `-e, --exporter` | Metadata exporter to use (default: `dataverse_json`) |
| `-p, --pid` / `-f, --pid-file` | One persistent id, or a file with one per line (one of the two is required) |
| `-d, --parent-dir` | Directory in which the `metadata_<host>` output directory is created (default: current directory) |
| `--delay` | Scale of the randomized pause between requests for a PID file; 1 is roughly 0.1–1 s, 0 disables it |
| `--skip-existing [EXT]` | Skip datasets that already have an exported file, to resume an interrupted export; give `json`, `xml` or `txt` as `--skip-existing=EXT` to count only that extension |
| `-q, --quiet` | Suppress terminal output |

Problems are logged to `dv-export-api.log` in the current directory, which is
only created when something is logged. The exit code is non-zero if a dataset
failed.

## oai-pmh

Harvests an OAI-PMH endpoint.

```bash
# list identifiers (optionally only recent ones, or one set)
uv run oai-pmh identifiers https://repo.example/oai -o ids.txt --from 2024-01-01
uv run oai-pmh identifiers https://repo.example/oai --set mySet -s

# download the records, one XML file per record
uv run oai-pmh records https://repo.example/oai -o ./records -m oai_dc
```

| Option | Description |
| --- | --- |
| `-m, --metadata-prefix` | Metadata prefix, default `oai_dc` |
| `--from` | Only records changed since this date (`YYYY-MM-DD` or `YYYY-MM-DDThh:mm:ssZ`) |
| `--set` | Restrict to an OAI-PMH set (`setSpec`) |
| `-o, --output-file` / `-o, --output-dir` | Identifier file (`identifiers`), or directory for the XML files (`records`, required) |
| `-s, --show-identifiers`, `-q, --quiet`, `-f, --force` | `identifiers` only: print each identifier, suppress output, overwrite an existing output file |

Both clients can also be used from Python: `harvesting.dv_export_api` and
`harvesting.oai_pmh`; the `*_cli` modules hold the command line interfaces.

## Tests

```bash
uv run pytest tests/harvesting
```

The tests use fake HTTP responses; no network is needed.

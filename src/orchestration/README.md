# Orchestration

Harvests metadata from Dataverse repositories and keeps MongoDB and/or
Elasticsearch up to date, using the [harvesting](../harvesting/README.md) and
[ingesting](../ingesting) code as libraries. Part of
[dv-metadata-mining](../../README.md).

```bash
cp src/orchestration/config.example.yml data/config.yml   # then edit it
uv run dv-orchestrate init                 # first time: harvest everything
uv run dv-orchestrate update               # later: only what changed
```

Both commands work on all configured repositories, or on the ones you name:
`uv run dv-orchestrate update dataverse.nl`. The configuration is read from
`data/config.yml`; use `-c FILE` or the environment variable `DV_CONFIG` for
another one.

## Configuration

A YAML file, see [`config.example.yml`](config.example.yml):

```yaml
defaults:                  # for all repositories; each can override them
  format: dataverse_json   # Dataverse exporter; also prefixes the run directories
  delay: 0.5               # pause between export requests (0 = none)
  overlap_minutes: 60      # an update starts this long before the previous run began
  keep_replaced: false     # keep replaced metadata files (gzipped) in the run

targets:                   # where to ingest; leave out what you do not use
  mongo:   {uri: "mongodb://localhost:27017", database: dv_metadata}
  elastic: {url: "http://localhost:9200", api_key_env: ELASTICSEARCH_API_KEY}

repositories:
  - url: https://dataverse.nl         # directory name: the host name, or `name:`
  - url: https://archaeology.datastations.nl
    name: archaeology
    targets: [elastic]                # default: every target above
```

| Repository key | Default | |
| --- | --- | --- |
| `url` | required | Base URL of the Dataverse; the metadata is exported with its export API |
| `name` | host name of `url` | Directory below `repositories/`, and the default MongoDB collection and Elasticsearch index |
| `oai_url` | `<url>/oai` | OAI-PMH endpoint, used to list the datasets (and what changed) |
| `set` | – | Only harvest this OAI-PMH set |
| `format` | `dataverse_json` | Dataverse exporter. Only JSON formats can be ingested into the targets |
| `targets` | all configured | Which of `mongo` and `elastic` to ingest into |
| `collection`, `index` | `name` | MongoDB collection, Elasticsearch index |
| `delay` | `0` | Scale of the randomized pause between export requests |
| `overlap_minutes` | `60` | See [update](#update) |
| `keep_replaced` | `false` | See [merge](#merge) |

`data_dir` (relative to the config file, default: the directory of the config
file) is the root of the application's data.

## Directory structure

```
data/                                        data_dir
├── config.yml
└── repositories/
    └── dataverse.nl/                        one directory per repository
        ├── identifiers.txt                  PIDs of all datasets in metadata/
        ├── metadata/                        the latest file of every dataset
        │   └── doi_10.34894_0A13GA.dataverse_json.json
        └── runs/
            └── dataverse_json_20261129T120000Z/   <format>_<start of the run, UTC>
                ├── run.json                 state of the run
                ├── identifiers.txt          PIDs listed in this run
                ├── metadata/                files of this run, until they are merged
                └── replaced/                older versions of replaced files (keep_replaced)
```

`identifiers.txt` files have one PID per line. The file name of a dataset is
derived from its PID, so the files of a run can always be found again from its
`identifiers.txt`.

## Commands

### init

Harvests all datasets of a repository for the first time: a full run.
`init` refuses to start for a repository that already has a completed run,
unless you use `--force` (harvest everything again).

### update

Harvests only what changed. The OAI-PMH request asks for datasets changed since
the start of the latest completed run, minus `overlap_minutes` as a safety margin
for clock differences and indexing delays (harvesting a dataset twice is
harmless). `update` needs a completed run, so run `init` first.

### The stages of a run

`init` and `update` do the same, with a different start date:

1. **identifiers** – list the PIDs with OAI-PMH into the run's `identifiers.txt`.
2. **harvest** – export the metadata of those PIDs into the run's `metadata/`.
3. **merge** – move the files into the repository's `metadata/`, replacing older
   versions, so the run's `metadata/` ends up empty. Then add the PIDs of the
   files to the repository's `identifiers.txt`. With `keep_replaced: true`, the
   replaced files are first stored gzipped in the run's `replaced/` directory,
   to be able to track changes at the cost of some disk space.
4. **ingest** – for each target, read the run's `identifiers.txt`, construct the
   file names from it, and ingest these files from the repository's `metadata/`.
   A changed dataset replaces its earlier documents: in MongoDB the documents
   with the same `_source_file` are deleted first, in Elasticsearch the document
   id (the file name) is the same.

The Elasticsearch ingest uses the [Dataverse normalization](../ingesting/elastic/README.md#dataverse-normalization).
The MongoDB ingest stores the JSON as it is, plus a `_source_file` field.

### Stopping and resuming

Every finished stage is recorded in the run's `run.json`, and files are written
so that an interruption never leaves a partial file. If a run is interrupted
(Ctrl-C, a crash, a network failure) or a stage fails, run the same command
again: it **resumes** the unfinished run instead of starting a new one. Finished
stages are skipped, datasets that were already exported are not requested
again, and a target that was already ingested is not ingested again. The run is
only complete, and used as the starting point of the next update, when all
stages are done. Only one command should run for a repository at a time.

### Failures

If some datasets cannot be exported, or some documents cannot be ingested, the
command reports them, exits with a non-zero status and leaves the run
unfinished; running it again retries them. If a failure is permanent, finish
the run anyway with `--accept-failures`. The failed datasets are then listed in
`run.json` and are not in `identifiers.txt`; a later update only fetches them
again if they change. One repository failing does not stop the others.

### ingest

`uv run dv-orchestrate ingest [REPOSITORY...] [-t mongo|elastic]` ingests *all*
harvested datasets of a repository into the targets again, without harvesting,
for example into a newly configured target. Existing documents are replaced.
An Elasticsearch mapping is only applied when the index is created, so after a
mapping change the index has to be deleted first.

### status

`uv run dv-orchestrate status [REPOSITORY...]` shows the number of datasets, the
latest completed run, and the stages of an unfinished run.

## Limitations

- Datasets that were deleted in the repository are not removed: the OAI-PMH
  client skips deleted records. They stay in the metadata files, the
  identifiers and the targets.
- One format per repository. To harvest a second format of the same
  repository, add it again with another `name` and `format`.
- Old runs are not compressed or removed; each is small, since its metadata is
  moved to the repository. `keep_replaced` is the only way old versions are kept.
- The targets are not checked for their availability before a run starts; a
  target that is down fails its ingest stage, after which the run can be resumed.

## Library use

```python
from pathlib import Path

from orchestration.config import load_config
from orchestration.workflow import Workflow

config = load_config(Path("data/config.yml"))
Workflow(config, config.repositories["dataverse.nl"]).update()
```

`workflow.py` uses `harvesting.oai_pmh.retrieve_identifiers`,
`harvesting.dv_export_api.export_dataset_metadata_for_pids`,
`ingesting.mongo.json_to_mongo.load` and
`ingesting.elastic.ingest.ingest_directory`; `layout.py` holds the directory
layout and run state, `config.py` the configuration, `targets.py` the ingesters and
`workflow_cli.py` the command line.

## Tests

```bash
uv run pytest tests/orchestration
```

The tests run the real harvesting code against a local fake Dataverse (OAI-PMH
and export API on localhost); the targets are replaced by fakes.

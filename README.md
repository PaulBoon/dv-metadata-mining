# dv-metadata-mining

Command line tool that ingests all JSON files from a directory into an
Elasticsearch index.

## Requirements

- [uv](https://docs.astral.sh/uv/) (manages Python ≥ 3.11 and dependencies)
- Docker with Compose (for the local Elasticsearch)

## Setup

```bash
uv sync
docker compose up -d      # Elasticsearch 9 on :9200 and Kibana on :5601
```

Wait until the services are up (`docker compose ps`; Kibana needs about a
minute before http://localhost:5601 responds). In Kibana, create a data view
for your index under *Stack Management → Data Views* to browse the documents
in *Discover*. Security is disabled
in `docker-compose.yml`; this is for local development only. Data is kept in
the `esdata` volume (`docker compose down -v` removes it).

## Usage

```bash
uv run dv-metadata-mining ingest DIRECTORY --index my-index [options]
```

| Option | Description |
| --- | --- |
| `-i, --index` | Target index (required; created with the Dataverse mapping if it does not exist) |
| `--url` | Elasticsearch URL, default `http://localhost:9200` (env `ELASTICSEARCH_URL`) |
| `--api-key` | API key for secured clusters (env `ELASTICSEARCH_API_KEY`) |
| `-r, --recursive` | Also ingest `.json` files in subdirectories |
| `--normalize / --raw` | Normalize Dataverse JSON and use the Dataverse index mapping (default), or index documents unchanged with dynamic mapping. See [Dataverse normalization](#dataverse-normalization) |
| `--recreate` | Delete and recreate the index first, so the current mapping is applied |
| `--max-nested-objects` | Elasticsearch limit of nested objects (files) per dataset, default 100000. See [Datasets with many files](#datasets-with-many-files) |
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
- Dataverse JSON is normalized by default, see
  [Dataverse normalization](#dataverse-normalization).
- Invalid files are reported on stderr and skipped; the rest is still ingested.
- Exit code is `1` if any file or document failed, `0` otherwise, `2` for
  usage errors.

## Dataverse normalization

By default (`--normalize`) the tool prepares [Dataverse](https://dataverse.org)
JSON (the `dataverse_json` export or the `/api/datasets` response) for
searching. Both parts are implemented in
[`dataverse.py`](src/dv_metadata_mining/dataverse.py).

### Why

In Dataverse JSON every metadata field is a wrapper
`{"typeName", "typeClass", "multiple", "value"}`, and `value` is a string, a
list of strings or (for compound fields) objects that contain further
wrappers. Indexed as is, Elasticsearch cannot map `...fields.value` (string in
one field, object in another) and rejects the documents with
`can't merge a non object mapping ... with an object mapping`. The wrappers
also make queries awkward (`fields.value` of which field?).

### Document changes

- Each field in `datasetVersion.metadataBlocks.<block>.fields` is replaced by
  a key named after its `typeName`, holding the unwrapped value.
- Compound fields become an object, or a list of objects, keyed by the child
  `typeName`. Controlled vocabulary and multiple-value fields stay lists.
- Dots in block and field names are replaced by `_`, because Elasticsearch
  reads dots as object paths.
- The API envelope `{"status": "OK", "data": {...}}` is removed, and
  `latestVersion` is handled like `datasetVersion`.
- Everything else (identifiers, license, `files`, ...) is left untouched.
  Documents without Dataverse metadata blocks pass through unchanged.

Before:

```json
{"datasetVersion": {"metadataBlocks": {"citation": {"fields": [
  {"typeName": "title", "typeClass": "primitive", "multiple": false, "value": "My data"},
  {"typeName": "author", "typeClass": "compound", "multiple": true, "value": [
    {"authorName": {"typeName": "authorName", "typeClass": "primitive",
                    "multiple": false, "value": "Doe, J"}}]}
]}}}}
```

After:

```json
{"datasetVersion": {"metadataBlocks": {"citation": {
  "title": "My data",
  "author": [{"authorName": "Doe, J"}]
}}}}
```

### Geographic locations

Locations are normalized in a separate step, `normalize_locations`, which runs
after the flattening above. Dataverse stores `dccd-latitude` and
`dccd-longitude` (WGS84, the coordinate system of GPS) as text. For every
entry of `dccd-location` the tool adds a `point`:

```json
"dccd-location": [{
  "dccd-latitude": "52.67438151550675",
  "dccd-longitude": "5.095091125206797",
  "point": {"lat": 52.67438151550675, "lon": 5.095091125206797}
}]
```

- `point` is a `geo_point`, so you can use `geo_distance` and bounding box
  queries, and show the datasets on a map in Kibana (*Maps*, using the
  `datasetVersion.metadataBlocks.dccd.dccd-location.point` field). The original
  latitude and longitude are kept, mapped as `double`.
- Surrounding spaces and a decimal comma (`52,67`) are accepted.
- An entry that is missing a coordinate, is not a number, or is out of range
  (latitude beyond ±90, longitude beyond ±180) gets no `point`, so
  Elasticsearch does not reject the whole dataset. It is reported on stderr as
  `warning: <file>: dccd-location: not a WGS84 location ...`; warnings do not
  change the exit code. This happens for example with projected coordinates
  (Dutch RD or UTM) entered in the latitude and longitude fields; they are
  not converted, since the coordinate system cannot be known for certain.
- Valid coordinates are not checked against a region: points outside the
  Netherlands are indexed as given.

Which compound fields hold coordinates is set in `GEO_FIELDS` in
[`dataverse.py`](src/dv_metadata_mining/dataverse.py), as (field, latitude
field, longitude field), so other fields can be added there.

```bash
# datasets within 10 km of a point
curl -s -H 'content-type: application/json' localhost:9200/dataverse/_search -d \
  '{"query":{"geo_distance":{"distance":"10km",
     "datasetVersion.metadataBlocks.dccd.dccd-location.point":{"lat":52.37,"lon":4.9}}}}'
```

### Index mapping

A new index gets an explicit mapping (`INDEX_MAPPING`) instead of dynamic
guessing:

| What | Mapping | Why |
| --- | --- | --- |
| Dates (`createTime`, `lastUpdateTime`, `releaseTime`, `publicationDate`, `citationDate`, `distributionDate`, `dateOfDeposit`, file `creationDate`/`publicationDate`) | `date`, malformed values ignored | range queries and sorting; one odd value does not fail the document |
| Date detection on other fields | off | free-form values (e.g. a year) in a field that first held a date would otherwise be rejected |
| Identifiers and codes (`identifier`, `persistentUrl`, `versionState`, license ids, file `md5`, `contentType`, DANS PIDs, ...) | `keyword` | exact match and aggregations |
| All other strings | `text` plus a `.keyword` sub-field (up to 8191 chars) | full-text search, and exact match/aggregations, e.g. on `citation.subject.keyword` |
| `datasetVersion.files` | `nested` | a query can combine conditions on one file, e.g. restricted *and* PDF |
| `dccd-location`: `point`, `dccd-latitude`, `dccd-longitude` | `geo_point`, `double` | geo queries and maps |
| `filesize`, file `id`, `restricted` | `long`, `boolean` | numeric range queries |

Compound fields such as `author` are plain objects, not `nested`: fields
across the entries of one list can match each other (author A's name with
author B's affiliation).

Examples:

```bash
# deposited in 2023 or later
curl -s -H 'content-type: application/json' localhost:9200/dataverse/_search -d \
  '{"query":{"range":{"datasetVersion.metadataBlocks.citation.dateOfDeposit":{"gte":"2023-01-01"}}}}'

# datasets with a restricted PDF
curl -s -H 'content-type: application/json' localhost:9200/dataverse/_search -d \
  '{"query":{"nested":{"path":"datasetVersion.files","query":{"bool":{"filter":[
     {"term":{"datasetVersion.files.restricted":true}},
     {"term":{"datasetVersion.files.dataFile.contentType":"application/pdf"}}]}}}}}'
```

### Datasets with many files

Every file in `datasetVersion.files` is a nested object, and Elasticsearch
allows only 10000 nested objects per document by default; larger datasets fail
with `The number of nested documents has exceeded the allowed limit of
[10000]`. The tool therefore sets `index.mapping.nested_objects.limit` to
100000 when it creates the index, and raises it on an existing index too
(it is a dynamic setting, so no re-creation is needed). Change it with
`--max-nested-objects`. Datasets with very many files make large documents
and slow queries on `files`; a dataset above the limit is reported as a failed
document and the rest is still ingested.

### Existing indexes

The mapping is only applied when the index is created; only the nested limit
above is also updated on an existing index. An index that already exists (for
example created by an earlier version without the current mapping) is used as
is. This can cause mapping conflicts, and it keeps old field types: an index
created before the location fields were mapped has `dccd-latitude` and
`dccd-longitude` as text and no `geo_point`. Re-create it with `--recreate`
(this deletes its documents; re-run the ingest afterwards, which is safe
because ids are deterministic):

```bash
uv run dv-metadata-mining ingest ./data -i dataverse -r --recreate
```

With `--raw` neither the normalization nor the mapping is applied.

## Development

```bash
uv run pytest
```

Tests mock the Elasticsearch bulk API, so no running server is needed.

Layout:

- `src/dv_metadata_mining/ingest.py` – file discovery, loading, index creation and bulk indexing
- `src/dv_metadata_mining/dataverse.py` – Dataverse normalization and index mapping
- `src/dv_metadata_mining/cli.py` – click command line interface
- `tests/` – pytest tests

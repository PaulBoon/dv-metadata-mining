# Elasticsearch ingest

Command line tool that ingests all JSON files from a directory into an
Elasticsearch index. Part of [dv-metadata-mining](../../../README.md); the
JSON files come, for example, from the [harvesting](../../harvesting/README.md)
tools.

## Requirements

- [uv](https://docs.astral.sh/uv/) (manages Python ≥ 3.11 and dependencies)
- Docker with Compose (for the local Elasticsearch)

## Setup

Run these from the repository root:

```bash
uv sync
docker compose -f src/ingesting/elastic/docker-compose.yml up -d
# Elasticsearch 9 on :9200 and Kibana on :5601
```

Add `-f src/ingesting/elastic/docker-compose.yml` to every `docker compose`
command, or run them from this directory.

Wait until the services are up (`docker compose ps`; Kibana needs about a
minute before http://localhost:5601 responds). In Kibana, create a data view
for your index under *Stack Management → Data Views* to browse the documents
in *Discover*. Security is disabled in [`docker-compose.yml`](docker-compose.yml);
this is for local development only. Data is kept in the `esdata` volume
(`docker compose down -v` removes it). The compose file sets the project name
`dv-metadata-mining`, so the volume is `dv-metadata-mining_esdata` regardless of
the directory it is run from.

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

Also runnable as `uv run python -m ingesting.elastic ingest ...`.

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
[`dataverse.py`](dataverse.py).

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

Locations are normalized in separate steps that run after the flattening
above: `normalize_locations` for points and `normalize_bounding_boxes` for
boxes (see below).

#### Points (`dccd-location`)

`normalize_locations` handles the DCCD coordinates. Dataverse stores `dccd-latitude` and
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
  `warning: <file>: dccd-location: not a valid WGS84 location ...`; warnings do not
  change the exit code. This happens for example with projected coordinates
  (Dutch RD or UTM) entered in the latitude and longitude fields; they are
  not converted, since the coordinate system cannot be known for certain.
- Valid coordinates are not checked against a region: points outside the
  Netherlands are indexed as given.

Which compound fields hold points is set in `GEO_FIELDS` in
[`dataverse.py`](dataverse.py), as (field, latitude
field, longitude field), so other fields can be added there.

```bash
# datasets within 10 km of a point
curl -s -H 'content-type: application/json' localhost:9200/dataverse/_search -d \
  '{"query":{"geo_distance":{"distance":"10km",
     "datasetVersion.metadataBlocks.dccd.dccd-location.point":{"lat":52.37,"lon":4.9}}}}'
```

#### Bounding boxes (`geographicBoundingBox`)

The `geospatial` metadata block has a compound field `geographicBoundingBox`
with `westLongitude`, `eastLongitude`, `northLatitude` and `southLatitude`
(WGS84). A dataset can have several boxes, which are all kept as a list.
`normalize_bounding_boxes` adds an `envelope` to every box:

```json
"geographicBoundingBox": [{
  "westLongitude": "3.3", "eastLongitude": "7.2",
  "northLatitude": "53.5", "southLatitude": "50.7",
  "envelope": {"type": "envelope", "coordinates": [[3.3, 53.5], [7.2, 50.7]]}
}]
```

- `envelope` is a `geo_shape` (GeoJSON envelope: `[[west, north], [east,
  south]]`). A box is an area, so search it with `geo_shape` queries using a
  point or polygon and the relation `intersects`, `within`, `contains` or
  `disjoint`. A dataset matches if any of its boxes does.
- A box with west greater than east crosses the antimeridian (longitude 180)
  and is indexed as such.
- A box with zero width and height (west = east, north = south) is a point and
  is kept.
- Coordinates a hair beyond the range, such as `180.000000335`, are rounding
  errors from GIS tools and are clamped to 180 (tolerance 0.001 degrees,
  `COORDINATE_TOLERANCE`). This applies to points as well.
- A box with a missing or non-numeric coordinate, a coordinate further out of
  range, or north below south gets no `envelope` and a `warning:` on stderr
  (as for points). It is not corrected, since it is unclear which value is
  wrong.
- The fields are set in `BOX_FIELDS` in `dataverse.py`.

```bash
# datasets with a bounding box that contains or touches a location
curl -s -H 'content-type: application/json' localhost:9200/dataverse/_search -d \
  '{"query":{"geo_shape":{"datasetVersion.metadataBlocks.geospatial.geographicBoundingBox.envelope":
     {"shape":{"type":"point","coordinates":[5.1,52.1]},"relation":"intersects"}}}}'
```

A dataset with a very large box (e.g. the whole world) matches most point
queries; combine with other criteria or use `within` to find boxes inside an
area.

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
| `geographicBoundingBox`: `envelope`, the four coordinates | `geo_shape`, `double` | area queries |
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
`dccd-longitude` as text and no `geo_point`, and likewise for the bounding box
fields. Re-create it with `--recreate`
(this deletes its documents; re-run the ingest afterwards, which is safe
because ids are deterministic):

```bash
uv run dv-metadata-mining ingest ./data -i dataverse -r --recreate
```

With `--raw` neither the normalization nor the mapping is applied.

## Tests

```bash
uv run pytest tests/ingesting/elastic
```

The tests mock the Elasticsearch bulk API, so no running server is needed.

Layout:

- `ingest.py` – file discovery, loading, index creation and bulk indexing
- `dataverse.py` – Dataverse normalization and index mapping
- `ingest_cli.py` – click command line interface of `ingest.py`
- `docker-compose.yml` – local Elasticsearch and Kibana

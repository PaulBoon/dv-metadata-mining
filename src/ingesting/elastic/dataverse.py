"""Normalization and Elasticsearch mapping for Dataverse JSON metadata."""

import math
from typing import Any

# Dataverse JSON: {"datasetVersion": {"metadataBlocks": {"<block>": {"fields":
# [{"typeName", "typeClass", "multiple", "value"}, ...]}}}}. The version is
# called "latestVersion" in API responses, which are wrapped in {"data": ...}.
VERSION_KEYS = ("datasetVersion", "latestVersion")

# Elasticsearch allows 10000 nested objects per document by default, but
# datasets with more files than that exist; each file is one nested object.
DEFAULT_NESTED_LIMIT = 100_000

# Compound fields that hold WGS84 coordinates: (field, latitude, longitude).
# Each entry of such a field gets a ``point`` (geo_point) next to the values.
GEO_FIELDS = (("dccd-location", "dccd-latitude", "dccd-longitude"),)

# Compound fields that hold WGS84 bounding boxes:
# (field, west longitude, east longitude, north latitude, south latitude).
# Each entry gets an ``envelope`` (geo_shape).
BOX_FIELDS = (
    (
        "geographicBoundingBox",
        "westLongitude",
        "eastLongitude",
        "northLatitude",
        "southLatitude",
    ),
)

# Coordinates this close beyond the valid range (e.g. 180.000000335 from
# rounding in GIS tools) are clamped instead of rejected.
COORDINATE_TOLERANCE = 1e-3

_DATE = {"type": "date", "ignore_malformed": True}
_KEYWORD = {"type": "keyword"}


def _props(**props: Any) -> dict[str, Any]:
    return {"properties": props}


# Explicit types for fields that dynamic mapping would get wrong:
# - date detection is off, since free-form values in a "date-like" field would
#   make later documents fail;
# - strings are text with a .keyword sub-field that accepts long values;
# - identifiers are exact-match keywords;
# - files are nested so a query can match several fields of the same file.
_VERSION_PROPERTIES = dict(
    versionState=_KEYWORD,
    latestVersionPublishingState=_KEYWORD,
    datasetPersistentId=_KEYWORD,
    createTime=_DATE,
    lastUpdateTime=_DATE,
    releaseTime=_DATE,
    publicationDate=_DATE,
    citationDate=_DATE,
    distributionDate=_DATE,
    license=_props(
        name=_KEYWORD,
        uri=_KEYWORD,
        rightsIdentifier=_KEYWORD,
        rightsIdentifierScheme=_KEYWORD,
    ),
    metadataBlocks=_props(
        citation=_props(
            dateOfDeposit=_DATE,
            distributionDate=_DATE,
            depositor={"type": "text", "fields": {"keyword": _KEYWORD}},
        ),
        dccd=_props(
            **{
                field: _props(
                    **{
                        lat: {"type": "double", "ignore_malformed": True},
                        lon: {"type": "double", "ignore_malformed": True},
                        "point": {"type": "geo_point"},
                    }
                )
                for field, lat, lon in GEO_FIELDS
            }
        ),
        geospatial=_props(
            **{
                field: _props(
                    **{
                        key: {"type": "double", "ignore_malformed": True}
                        for key in (west, east, north, south)
                    },
                    envelope={"type": "geo_shape"},
                )
                for field, west, east, north, south in BOX_FIELDS
            }
        ),
        dansDataVaultMetadata=_props(
            dansDataversePid=_KEYWORD,
            dansDataversePidVersion=_KEYWORD,
            dansBagId=_KEYWORD,
            dansNbn=_KEYWORD,
        ),
    ),
    files={
        "type": "nested",
        "properties": dict(
            categories=_KEYWORD,
            restricted={"type": "boolean"},
            dataFile=_props(
                id={"type": "long"},
                persistentId=_KEYWORD,
                contentType=_KEYWORD,
                friendlyType=_KEYWORD,
                filesize={"type": "long"},
                md5=_KEYWORD,
                checksum=_props(type=_KEYWORD, value=_KEYWORD),
                storageIdentifier=_KEYWORD,
                creationDate=_DATE,
                publicationDate=_DATE,
            ),
        ),
    },
)

INDEX_MAPPING: dict[str, Any] = {
    "date_detection": False,
    "dynamic_templates": [
        {
            "strings": {
                "match_mapping_type": "string",
                "mapping": {
                    "type": "text",
                    # Lucene's limit for a single term is 32766 bytes
                    "fields": {"keyword": {"type": "keyword", "ignore_above": 8191}},
                },
            }
        }
    ],
    "properties": dict(
        protocol=_KEYWORD,
        authority=_KEYWORD,
        identifier=_KEYWORD,
        persistentUrl=_KEYWORD,
        publicationDate=_DATE,
        datasetVersion=_props(**_VERSION_PROPERTIES),
        latestVersion=_props(**_VERSION_PROPERTIES),
    ),
}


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
    return {
        _safe_name(k): _unwrap_field(v) if isinstance(v, dict) else v
        for k, v in value.items()
    }


def _safe_name(name: str) -> str:
    # Elasticsearch treats dots in field names as object paths
    return name.replace(".", "_")


def _parse_coordinate(value: Any, limit: float) -> float | None:
    """Return ``value`` as a number within +-``limit``, else None.

    Accepts surrounding spaces and a decimal comma. A value just beyond the
    limit (see ``COORDINATE_TOLERANCE``) is clamped to it.
    """
    if isinstance(value, str):
        value = value.strip().replace(",", ".")
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or abs(number) > limit + COORDINATE_TOLERANCE:
        return None
    return max(-limit, min(limit, number))


def _entries(block: Any, field: str) -> list[dict[str, Any]]:
    """The entries of a compound field, which may be a single object."""
    value = block.get(field) if isinstance(block, dict) else None
    if isinstance(value, dict):
        value = [value]
    return [e for e in value if isinstance(e, dict)] if isinstance(value, list) else []


def _warn(
    warnings: list[str] | None, field: str, entry: dict[str, Any], keys: tuple[str, ...]
) -> None:
    if warnings is not None and any(k in entry for k in keys):
        values = ", ".join(f"{k}={entry.get(k)!r}" for k in keys)
        warnings.append(f"{field}: not a valid WGS84 location, not indexed ({values})")


def normalize_locations(
    blocks: dict[str, Any], warnings: list[str] | None = None
) -> None:
    """Add a WGS84 ``point`` (``{"lat", "lon"}``) to each location entry.

    Works on normalized metadata blocks, in place. Latitude and longitude are
    stored as text in Dataverse and may use a decimal comma. Entries that are
    missing a coordinate or are outside the WGS84 range (for instance
    projected coordinates in the wrong field) get no ``point``, so
    Elasticsearch does not reject the whole document; they are reported in
    ``warnings``.
    """
    for block in blocks.values():
        for field, lat_key, lon_key in GEO_FIELDS:
            for entry in _entries(block, field):
                lat = _parse_coordinate(entry.get(lat_key), 90)
                lon = _parse_coordinate(entry.get(lon_key), 180)
                if lat is not None and lon is not None:
                    entry["point"] = {"lat": lat, "lon": lon}
                else:
                    _warn(warnings, field, entry, (lat_key, lon_key))


def normalize_bounding_boxes(
    blocks: dict[str, Any], warnings: list[str] | None = None
) -> None:
    """Add a GeoJSON ``envelope`` to each WGS84 bounding box entry.

    Works on normalized metadata blocks, in place. The envelope is indexed as
    a ``geo_shape``, so it can be searched with a point or an area. A box with
    west greater than east crosses the antimeridian (longitude 180), which
    Elasticsearch supports. Entries with a missing or out-of-range coordinate,
    or with north below south, get no ``envelope`` and are reported in
    ``warnings``.
    """
    for block in blocks.values():
        for field, west_key, east_key, north_key, south_key in BOX_FIELDS:
            for entry in _entries(block, field):
                west = _parse_coordinate(entry.get(west_key), 180)
                east = _parse_coordinate(entry.get(east_key), 180)
                north = _parse_coordinate(entry.get(north_key), 90)
                south = _parse_coordinate(entry.get(south_key), 90)
                if None in (west, east, north, south) or north < south:
                    _warn(warnings, field, entry, (west_key, east_key, north_key, south_key))
                else:
                    entry["envelope"] = {
                        "type": "envelope",
                        "coordinates": [[west, north], [east, south]],
                    }


def _normalize_version(version: Any, warnings: list[str] | None) -> Any:
    blocks = version.get("metadataBlocks") if isinstance(version, dict) else None
    if not isinstance(blocks, dict):
        return version
    flat = {}
    for name, block in blocks.items():
        fields = block.get("fields") if isinstance(block, dict) else None
        if not isinstance(fields, list) or not all(
            isinstance(f, dict) and "typeName" in f for f in fields
        ):
            return version
        flat[_safe_name(name)] = {_safe_name(f["typeName"]): _unwrap_field(f) for f in fields}
    normalize_locations(flat, warnings)
    normalize_bounding_boxes(flat, warnings)
    return {**version, "metadataBlocks": flat}


def normalize_dataverse(
    doc: dict[str, Any], warnings: list[str] | None = None
) -> dict[str, Any]:
    """Flatten Dataverse metadata blocks to ``{block: {typeName: value}}``.

    In Dataverse JSON a field's ``value`` is a string, list or object
    depending on the field, which makes Elasticsearch reject documents with
    mapping conflicts. Unwrapping the ``{typeName, typeClass, value}`` wrappers
    gives each field a stable name and type; compound fields become objects
    (or lists of objects) keyed by their child ``typeName``.

    Location fields also get a geo point and bounding boxes a geo shape, see
    :func:`normalize_locations` and :func:`normalize_bounding_boxes`; problems
    are appended to ``warnings``. The API envelope
    ``{"status": "OK", "data": {...}}`` is removed. Documents without
    Dataverse metadata blocks are returned unchanged.
    """
    if doc.get("status") == "OK" and isinstance(doc.get("data"), dict):
        doc = doc["data"]
    for key in VERSION_KEYS:
        if key in doc:
            doc = {**doc, key: _normalize_version(doc[key], warnings)}
    return doc

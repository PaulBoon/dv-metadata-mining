"""Normalization and Elasticsearch mapping for Dataverse JSON metadata."""

from typing import Any

# Dataverse JSON: {"datasetVersion": {"metadataBlocks": {"<block>": {"fields":
# [{"typeName", "typeClass", "multiple", "value"}, ...]}}}}. The version is
# called "latestVersion" in API responses, which are wrapped in {"data": ...}.
VERSION_KEYS = ("datasetVersion", "latestVersion")

# Elasticsearch allows 10000 nested objects per document by default, but
# datasets with more files than that exist; each file is one nested object.
DEFAULT_NESTED_LIMIT = 100_000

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


def _normalize_version(version: Any) -> Any:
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
    return {**version, "metadataBlocks": flat}


def normalize_dataverse(doc: dict[str, Any]) -> dict[str, Any]:
    """Flatten Dataverse metadata blocks to ``{block: {typeName: value}}``.

    In Dataverse JSON a field's ``value`` is a string, list or object
    depending on the field, which makes Elasticsearch reject documents with
    mapping conflicts. Unwrapping the ``{typeName, typeClass, value}`` wrappers
    gives each field a stable name and type; compound fields become objects
    (or lists of objects) keyed by their child ``typeName``.

    The API envelope ``{"status": "OK", "data": {...}}`` is removed. Documents
    without Dataverse metadata blocks are returned unchanged.
    """
    if doc.get("status") == "OK" and isinstance(doc.get("data"), dict):
        doc = doc["data"]
    for key in VERSION_KEYS:
        if key in doc:
            doc = {**doc, key: _normalize_version(doc[key])}
    return doc

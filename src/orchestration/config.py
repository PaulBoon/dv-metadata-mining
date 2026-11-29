"""Configuration of the harvest-and-ingest workflow, read from a YAML file."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

DEFAULT_FORMAT = "dataverse_json"
TARGET_TYPES = ("mongo", "elastic")


class ConfigError(Exception):
    """The configuration file is missing or invalid."""


@dataclass
class MongoTarget:
    uri: str = "mongodb://localhost:27017"
    database: str = "dv_metadata"


@dataclass
class ElasticTarget:
    url: str = "http://localhost:9200"
    api_key_env: str | None = None  # name of the environment variable with the API key


@dataclass
class Repository:
    name: str  # directory name below ``repositories``
    url: str  # base URL of the Dataverse; its OAI-PMH endpoint is oai_url
    oai_url: str
    oai_set: str | None = None
    format: str = DEFAULT_FORMAT  # Dataverse exporter; also prefixes the run directories
    targets: list[str] = field(default_factory=list)
    collection: str = ""  # MongoDB collection, default: name
    index: str = ""  # Elasticsearch index, default: name
    delay: float = 0.0  # scale of the pause between export requests
    overlap_minutes: int = 60  # an update starts this long before the last run
    keep_replaced: bool = False  # keep replaced metadata files (gzipped) in the run


@dataclass
class Config:
    data_dir: Path
    mongo: MongoTarget | None
    elastic: ElasticTarget | None
    repositories: dict[str, Repository]

    def repository_dir(self, repository: Repository) -> Path:
        return self.data_dir / "repositories" / repository.name


def load_config(path: Path) -> Config:
    """Read and validate the configuration file."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise ConfigError(f"Cannot read {path}: {e}") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"Invalid YAML in {path}: {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    unknown = set(raw) - {"data_dir", "defaults", "targets", "repositories"}
    if unknown:
        raise ConfigError(f"{path}: unknown keys {sorted(unknown)}")

    data_dir = (path.parent / raw.get("data_dir", ".")).resolve()
    targets = _mapping(raw.get("targets"), "targets")
    unknown = set(targets) - set(TARGET_TYPES)
    if unknown:
        raise ConfigError(f"targets: unknown target types {sorted(unknown)}")
    mongo = _build(MongoTarget, targets["mongo"], "targets.mongo") if "mongo" in targets else None
    elastic = (
        _build(ElasticTarget, targets["elastic"], "targets.elastic") if "elastic" in targets else None
    )
    configured = [name for name, t in (("mongo", mongo), ("elastic", elastic)) if t]

    defaults = _mapping(raw.get("defaults"), "defaults")
    repositories: dict[str, Repository] = {}
    entries = raw.get("repositories")
    if not isinstance(entries, list) or not entries:
        raise ConfigError("repositories: expected a non-empty list")
    for i, entry in enumerate(entries):
        where = f"repositories[{i}]"
        entry = {**defaults, **_mapping(entry, where)}
        repository = _repository(entry, configured, where)
        if repository.name in repositories:
            raise ConfigError(f"{where}: duplicate repository name {repository.name!r}")
        repositories[repository.name] = repository
    return Config(data_dir, mongo, elastic, repositories)


def _repository(entry: dict[str, Any], configured: list[str], where: str) -> Repository:
    url = entry.pop("url", None)
    if not url or not urlparse(url).netloc:
        raise ConfigError(f"{where}: 'url' must be a full URL, such as https://dataverse.nl")
    name = entry.pop("name", None) or urlparse(url).netloc
    if "/" in name or name in (".", ".."):
        raise ConfigError(f"{where}: invalid name {name!r}")
    targets = entry.pop("targets", configured)
    if not isinstance(targets, list) or set(targets) - set(configured):
        raise ConfigError(
            f"{where}: targets must be a list of configured targets {configured}, got {targets!r}"
        )
    oai_set = entry.pop("set", None)
    oai_url = entry.pop("oai_url", None) or url.rstrip("/") + "/oai"
    repository = _build(
        Repository,
        {"name": name, "url": url, "oai_url": oai_url, "oai_set": oai_set, "targets": targets, **entry},
        where,
    )
    repository.collection = repository.collection or name
    repository.index = repository.index or name
    return repository


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: expected a mapping")
    return dict(value)


def _build(cls: type, values: Any, where: str):
    values = _mapping(values, where)
    try:
        return cls(**values)
    except TypeError as e:
        raise ConfigError(f"{where}: {e}") from e

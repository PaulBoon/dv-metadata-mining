import pytest

from orchestration.config import ConfigError, load_config


def write(tmp_path, text):
    path = tmp_path / "config.yml"
    path.write_text(text)
    return path


def test_defaults_and_overrides(tmp_path):
    config = load_config(
        write(
            tmp_path,
            """
data_dir: app
defaults: {delay: 0.5, format: ddi}
targets:
  mongo: {database: mydb}
  elastic: {}
repositories:
  - url: https://dataverse.nl
  - url: https://archaeology.datastations.nl/
    name: arch
    delay: 2
    targets: [elastic]
    set: s1
""",
        )
    )
    assert config.data_dir == (tmp_path / "app").resolve()
    assert config.mongo.database == "mydb" and config.elastic.url == "http://localhost:9200"

    nl = config.repositories["dataverse.nl"]  # the name defaults to the host name
    assert (nl.oai_url, nl.delay, nl.format, nl.targets) == ("https://dataverse.nl/oai", 0.5, "ddi", ["mongo", "elastic"])
    assert (nl.collection, nl.index) == ("dataverse.nl", "dataverse.nl")

    arch = config.repositories["arch"]
    assert (arch.oai_url, arch.delay, arch.targets, arch.oai_set) == (
        "https://archaeology.datastations.nl/oai",
        2,
        ["elastic"],
        "s1",
    )
    assert config.repository_dir(arch) == config.data_dir / "repositories" / "arch"


def test_data_dir_defaults_to_the_directory_of_the_config(tmp_path):
    config = load_config(write(tmp_path, "repositories: [{url: 'https://a.example'}]"))
    assert config.data_dir == tmp_path.resolve()
    assert config.repositories["a.example"].targets == []


@pytest.mark.parametrize(
    "text, message",
    [
        ("", "expected a mapping"),
        ("repositories: []", "non-empty list"),
        ("repositories: [{name: x}]", "'url' must be a full URL"),
        ("repositories: [{url: example.org}]", "'url' must be a full URL"),
        ("repositories: [{url: 'https://a.example', targets: [mongo]}]", "configured targets"),
        ("targets: {solr: {}}\nrepositories: [{url: 'https://a.example'}]", "unknown target types"),
        ("repositories: [{url: 'https://a.example', delay2: 1}]", "unexpected keyword"),
        ("colour: red\nrepositories: [{url: 'https://a.example'}]", "unknown keys"),
        ("repositories: [{url: 'https://a.example'}, {url: 'https://a.example/x'}]", "duplicate"),
        ("repositories: [{url: 'https://a.example', name: ../x}]", "invalid name"),
        ("a: [", "Invalid YAML"),
    ],
)
def test_invalid_configurations(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load_config(write(tmp_path, text))


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="Cannot read"):
        load_config(tmp_path / "nope.yml")

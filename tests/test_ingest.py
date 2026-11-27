import json
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from dv_metadata_mining.cli import main
from dv_metadata_mining.ingest import (
    find_json_files,
    ingest_directory,
    load_documents,
    normalize_dataverse,
)


@pytest.fixture
def data_dir(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps({"title": "A"}))
    (tmp_path / "list.json").write_text(json.dumps([{"n": 1}, {"n": 2}]))
    (tmp_path / "notes.txt").write_text("ignored")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "b.json").write_text(json.dumps({"title": "B"}))
    return tmp_path


def test_find_json_files_non_recursive(data_dir):
    names = [p.name for p in find_json_files(data_dir)]
    assert names == ["a.json", "list.json"]


def test_find_json_files_recursive(data_dir):
    names = [p.relative_to(data_dir).as_posix() for p in find_json_files(data_dir, True)]
    assert names == ["a.json", "list.json", "sub/b.json"]


def test_load_documents_object_and_list(data_dir):
    assert load_documents(data_dir / "a.json", data_dir) == [("a.json", {"title": "A"})]
    assert load_documents(data_dir / "list.json", data_dir) == [
        ("list.json#0", {"n": 1}),
        ("list.json#1", {"n": 2}),
    ]


def test_load_documents_rejects_scalar(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("42")
    with pytest.raises(ValueError):
        load_documents(p, tmp_path)


def fake_bulk(client, actions, **kwargs):
    fake_bulk.actions = list(actions)
    for _ in fake_bulk.actions:
        yield True, {}


def test_ingest_directory_builds_actions_and_skips_invalid(data_dir):
    (data_dir / "bad.json").write_text("{not json")
    with patch("dv_metadata_mining.ingest.helpers.streaming_bulk", fake_bulk):
        result = ingest_directory(object(), data_dir, "idx", recursive=True)

    ids = [a["_id"] for a in fake_bulk.actions]
    assert ids == ["a.json", "list.json#0", "list.json#1", "sub/b.json"]
    assert all(a["_index"] == "idx" for a in fake_bulk.actions)
    assert result.files_found == 4
    assert result.files_failed == 1
    assert result.documents_indexed == 4
    assert "bad.json" in result.errors[0]


def test_ingest_directory_counts_failed_documents(data_dir):
    def failing_bulk(client, actions, **kwargs):
        for _ in actions:
            yield False, {"index": {"error": "boom"}}

    with patch("dv_metadata_mining.ingest.helpers.streaming_bulk", failing_bulk):
        result = ingest_directory(object(), data_dir, "idx")
    assert result.documents_failed == 3
    assert result.documents_indexed == 0


def test_cli_ingest_success(data_dir):
    with patch("dv_metadata_mining.ingest.helpers.streaming_bulk", fake_bulk):
        res = CliRunner().invoke(main, ["ingest", str(data_dir), "--index", "idx"])
    assert res.exit_code == 0, res.output
    assert "Documents indexed: 3" in res.output


def test_cli_exit_code_on_invalid_file(data_dir):
    (data_dir / "bad.json").write_text("nope")
    with patch("dv_metadata_mining.ingest.helpers.streaming_bulk", fake_bulk):
        res = CliRunner().invoke(main, ["ingest", str(data_dir), "-i", "idx"])
    assert res.exit_code == 1


def test_cli_requires_index(data_dir):
    res = CliRunner().invoke(main, ["ingest", str(data_dir)])
    assert res.exit_code == 2


DATAVERSE_DOC = {
    "id": 1,
    "datasetVersion": {
        "metadataBlocks": {
            "citation": {
                "fields": [
                    {"typeName": "title", "typeClass": "primitive", "value": "T"},
                    {
                        "typeName": "author",
                        "typeClass": "compound",
                        "multiple": True,
                        "value": [
                            {
                                "authorName": {
                                    "typeName": "authorName",
                                    "typeClass": "primitive",
                                    "value": "Doe, J",
                                }
                            }
                        ],
                    },
                    {
                        "typeName": "subject",
                        "typeClass": "controlledVocabulary",
                        "value": ["Law"],
                    },
                ]
            }
        }
    },
}


def test_normalize_dataverse_flattens_fields():
    out = normalize_dataverse(DATAVERSE_DOC)
    assert out["datasetVersion"]["metadataBlocks"] == {
        "citation": {
            "title": "T",
            "author": [{"authorName": "Doe, J"}],
            "subject": ["Law"],
        }
    }
    assert out["id"] == 1


def test_normalize_leaves_other_documents_untouched():
    doc = {"title": "x", "datasetVersion": {"metadataBlocks": "odd"}}
    assert normalize_dataverse(doc) == doc
    assert normalize_dataverse({"a": 1}) == {"a": 1}


def test_ingest_normalizes_unless_raw(tmp_path):
    (tmp_path / "d.json").write_text(json.dumps(DATAVERSE_DOC))
    with patch("dv_metadata_mining.ingest.helpers.streaming_bulk", fake_bulk):
        ingest_directory(object(), tmp_path, "idx")
        normalized = fake_bulk.actions[0]["_source"]
        ingest_directory(object(), tmp_path, "idx", normalize=False)
        raw = fake_bulk.actions[0]["_source"]
    assert normalized["datasetVersion"]["metadataBlocks"]["citation"]["title"] == "T"
    assert raw == DATAVERSE_DOC

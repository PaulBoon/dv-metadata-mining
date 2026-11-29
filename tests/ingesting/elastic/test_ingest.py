import json
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from ingesting.elastic.ingest_cli import main
from ingesting.elastic.dataverse import (
    INDEX_MAPPING,
    normalize_bounding_boxes,
    normalize_dataverse,
    normalize_locations,
)
from ingesting.elastic.ingest import (
    find_json_files,
    ingest_directory,
    load_documents,
    prepare_index,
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
    with patch("ingesting.elastic.ingest.helpers.streaming_bulk", fake_bulk):
        result = ingest_directory(MagicMock(), data_dir, "idx", recursive=True)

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

    with patch("ingesting.elastic.ingest.helpers.streaming_bulk", failing_bulk):
        result = ingest_directory(MagicMock(), data_dir, "idx")
    assert result.documents_failed == 3
    assert result.documents_indexed == 0


def test_cli_ingest_success(data_dir):
    with (
        patch("ingesting.elastic.ingest_cli.Elasticsearch"),
        patch("ingesting.elastic.ingest.helpers.streaming_bulk", fake_bulk),
    ):
        res = CliRunner().invoke(main, ["ingest", str(data_dir), "--index", "idx"])
    assert res.exit_code == 0, res.output
    assert "Documents indexed: 3" in res.output


def test_cli_exit_code_on_invalid_file(data_dir):
    (data_dir / "bad.json").write_text("nope")
    with (
        patch("ingesting.elastic.ingest_cli.Elasticsearch"),
        patch("ingesting.elastic.ingest.helpers.streaming_bulk", fake_bulk),
    ):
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
    with patch("ingesting.elastic.ingest.helpers.streaming_bulk", fake_bulk):
        ingest_directory(MagicMock(), tmp_path, "idx")
        normalized = fake_bulk.actions[0]["_source"]
        ingest_directory(MagicMock(), tmp_path, "idx", normalize=False)
        raw = fake_bulk.actions[0]["_source"]
    assert normalized["datasetVersion"]["metadataBlocks"]["citation"]["title"] == "T"
    assert raw == DATAVERSE_DOC


def test_normalize_unwraps_api_envelope_and_latest_version():
    doc = {
        "status": "OK",
        "data": {"latestVersion": DATAVERSE_DOC["datasetVersion"], "id": 7},
    }
    out = normalize_dataverse(doc)
    assert out["id"] == 7
    assert out["latestVersion"]["metadataBlocks"]["citation"]["title"] == "T"


def test_normalize_replaces_dots_in_field_names():
    doc = {
        "datasetVersion": {
            "metadataBlocks": {
                "my.block": {
                    "fields": [{"typeName": "a.b", "typeClass": "primitive", "value": "v"}]
                }
            }
        }
    }
    assert normalize_dataverse(doc)["datasetVersion"]["metadataBlocks"] == {
        "my_block": {"a_b": "v"}
    }


def test_prepare_index_creates_with_mapping_only_when_missing():
    client = MagicMock()
    client.indices.exists.return_value.body = False
    assert prepare_index(client, "idx") is True
    client.indices.create.assert_called_once_with(
        index="idx",
        mappings=INDEX_MAPPING,
        settings={"index.mapping.nested_objects.limit": 100_000},
    )

    client = MagicMock()
    client.indices.exists.return_value.body = True
    assert prepare_index(client, "idx", nested_limit=50) is False
    client.indices.create.assert_not_called()
    client.indices.put_settings.assert_called_once_with(
        index="idx", settings={"index.mapping.nested_objects.limit": 50}
    )


def test_prepare_index_recreate_deletes_first():
    client = MagicMock()
    client.indices.exists.return_value.body = True
    assert prepare_index(client, "idx", recreate=True) is True
    client.indices.delete.assert_called_once_with(index="idx")
    client.indices.create.assert_called_once()


def location_doc(*pairs):
    entries = [
        {
            k: {"typeName": k, "typeClass": "primitive", "value": v}
            for k, v in (("dccd-latitude", lat), ("dccd-longitude", lon))
        }
        for lat, lon in pairs
    ]
    field = {"typeName": "dccd-location", "typeClass": "compound", "value": entries}
    return {"datasetVersion": {"metadataBlocks": {"dccd": {"fields": [field]}}}}


def locations(doc):
    return doc["datasetVersion"]["metadataBlocks"]["dccd"]["dccd-location"]


def test_locations_get_wgs84_point():
    out = normalize_dataverse(location_doc(("52.67", "5.09"), (" 51,5 ", "4,25")))
    assert [e["point"] for e in locations(out)] == [
        {"lat": 52.67, "lon": 5.09},
        {"lat": 51.5, "lon": 4.25},
    ]
    assert locations(out)[0]["dccd-latitude"] == "52.67"


@pytest.mark.parametrize(
    "lat, lon",
    [("168115.0", "462054.0"), ("52.1", "181"), ("", "5.0"), ("abc", "5"), ("nan", "5")],
)
def test_invalid_locations_get_no_point_and_a_warning(lat, lon):
    warnings = []
    out = normalize_dataverse(location_doc(("52.0", "5.0"), (lat, lon)), warnings)
    assert "point" in locations(out)[0]
    assert "point" not in locations(out)[1]
    assert len(warnings) == 1 and "not a valid WGS84 location" in warnings[0]


def test_normalize_locations_ignores_other_blocks():
    blocks = {"citation": {"title": "x"}, "dccd": {"dccd-location": "odd"}}
    normalize_locations(blocks)
    assert blocks == {"citation": {"title": "x"}, "dccd": {"dccd-location": "odd"}}


def test_ingest_reports_location_warnings(tmp_path):
    (tmp_path / "d.json").write_text(json.dumps(location_doc(("5131905.0", "486845.0"))))
    with patch("ingesting.elastic.ingest.helpers.streaming_bulk", fake_bulk):
        result = ingest_directory(MagicMock(), tmp_path, "idx")
    assert result.warnings[0].startswith("d.json: dccd-location")
    assert "point" not in locations(fake_bulk.actions[0]["_source"])[0]


BOX_KEYS = ("westLongitude", "eastLongitude", "northLatitude", "southLatitude")


def box_doc(*boxes):
    entries = [
        {k: {"typeName": k, "typeClass": "primitive", "value": v} for k, v in zip(BOX_KEYS, b)}
        for b in boxes
    ]
    field = {"typeName": "geographicBoundingBox", "typeClass": "compound", "value": entries}
    return {"datasetVersion": {"metadataBlocks": {"geospatial": {"fields": [field]}}}}


def boxes(doc):
    return doc["datasetVersion"]["metadataBlocks"]["geospatial"]["geographicBoundingBox"]


def test_bounding_boxes_get_envelopes():
    out = normalize_dataverse(box_doc(("3.3", "7.2", "53.5", "50.7"), ("-180", "180.000000335", "77.7", "41.2")))
    assert [b["envelope"] for b in boxes(out)] == [
        {"type": "envelope", "coordinates": [[3.3, 53.5], [7.2, 50.7]]},
        {"type": "envelope", "coordinates": [[-180.0, 77.7], [180.0, 41.2]]},
    ]
    assert boxes(out)[0]["westLongitude"] == "3.3"


def test_bounding_box_crossing_antimeridian_and_degenerate_are_kept():
    out = normalize_dataverse(box_doc(("170", "-170", "10", "-10"), ("5", "5", "9", "9")))
    assert all("envelope" in b for b in boxes(out))
    assert boxes(out)[0]["envelope"]["coordinates"] == [[170.0, 10.0], [-170.0, -10.0]]


@pytest.mark.parametrize(
    "box",
    [
        ("3", "7", "50", "53"),  # north below south
        ("3", "7", "95", "50"),
        ("3", "190", "53", "50"),
        ("3", "", "53", "50"),
        ("x", "7", "53", "50"),
    ],
)
def test_invalid_bounding_boxes_get_no_envelope_and_a_warning(box):
    warnings = []
    out = normalize_dataverse(box_doc(("3", "7", "53", "50"), box), warnings)
    assert "envelope" in boxes(out)[0]
    assert "envelope" not in boxes(out)[1]
    assert len(warnings) == 1 and "geographicBoundingBox" in warnings[0]


def test_normalize_bounding_boxes_ignores_other_blocks():
    blocks = {"geospatial": {"geographicBoundingBox": "odd"}, "citation": {}}
    normalize_bounding_boxes(blocks)
    assert blocks["geospatial"] == {"geographicBoundingBox": "odd"}


def test_ingest_only_the_given_files_with_ids_relative_to_the_directory(data_dir):
    with patch("ingesting.elastic.ingest.helpers.streaming_bulk", fake_bulk):
        result = ingest_directory(MagicMock(), data_dir, "idx", files=[data_dir / "sub" / "b.json"])
    assert [a["_id"] for a in fake_bulk.actions] == ["sub/b.json"]
    assert result.files_found == 1

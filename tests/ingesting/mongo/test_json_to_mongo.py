import json

import pytest

from ingesting.mongo import json_to_mongo


class FakeCollection:
    def __init__(self):
        self.docs = []

    def insert_many(self, docs, ordered=True):
        self.docs.extend(docs)

    def delete_many(self, query):
        self.docs = [d for d in self.docs if d["_source_file"] != query["_source_file"]]


@pytest.fixture
def data_dir(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps({"title": "A"}))
    (tmp_path / "list.json").write_text(json.dumps([{"n": 1}, {"n": 2}]))
    (tmp_path / "lines.jsonl").write_text('{"l": 1}\n\n{"l": 2}\n')
    (tmp_path / "notes.txt").write_text("ignored")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "b.json").write_text(json.dumps({"title": "B"}))
    return tmp_path


def test_iter_docs_handles_object_array_and_jsonl(data_dir):
    assert list(json_to_mongo.iter_docs(data_dir / "a.json")) == [{"title": "A"}]
    assert list(json_to_mongo.iter_docs(data_dir / "list.json")) == [{"n": 1}, {"n": 2}]
    assert list(json_to_mongo.iter_docs(data_dir / "lines.jsonl")) == [{"l": 1}, {"l": 2}]


def test_load_inserts_documents_with_source_file(data_dir, capsys):
    coll = FakeCollection()
    json_to_mongo.load(str(data_dir), coll)
    stored = sorted(
        (d["_source_file"], json.dumps({k: v for k, v in d.items() if k != "_source_file"}))
        for d in coll.docs
    )
    assert stored == [
        ("a.json", '{"title": "A"}'),
        ("lines.jsonl", '{"l": 1}'),
        ("lines.jsonl", '{"l": 2}'),
        ("list.json", '{"n": 1}'),
        ("list.json", '{"n": 2}'),
        ("sub/b.json", '{"title": "B"}'),
    ]
    assert "Inserted 6 documents; 0 files failed" in capsys.readouterr().out


def test_load_skips_invalid_json_and_oversized_documents(data_dir, monkeypatch, capsys):
    (data_dir / "bad.json").write_text("{not json")
    (data_dir / "big.json").write_text(json.dumps({"x": "y" * 1000}))
    monkeypatch.setattr(json_to_mongo, "MAX_DOC_BYTES", 500)
    coll = FakeCollection()
    json_to_mongo.load(str(data_dir), coll)
    captured = capsys.readouterr()
    assert len(coll.docs) == 6 and all(d["_source_file"] != "big.json" for d in coll.docs)
    assert "1 files failed to parse; 1 documents skipped" in captured.out
    assert "bad.json" in captured.err and "exceeds" in captured.err


def test_load_only_the_given_files_and_return_counts(data_dir):
    coll = FakeCollection()
    counts = json_to_mongo.load(str(data_dir), coll, files=[data_dir / "a.json", data_dir / "sub" / "b.json"])
    assert sorted(d["_source_file"] for d in coll.docs) == ["a.json", "sub/b.json"]
    assert counts == (2, 0, 0)


def test_load_with_replace_does_not_duplicate_and_keeps_old_documents_of_bad_files(data_dir):
    coll = FakeCollection()
    json_to_mongo.load(str(data_dir), coll, replace=True)
    (data_dir / "a.json").write_text(json.dumps({"title": "A2"}))
    (data_dir / "list.json").write_text("{not json")
    json_to_mongo.load(str(data_dir), coll, replace=True)

    titles = sorted(d["title"] for d in coll.docs if "title" in d)
    assert titles == ["A2", "B"]
    assert sorted(d["n"] for d in coll.docs if "n" in d) == [1, 2]  # the unparsable file kept its documents
    assert len(coll.docs) == 6

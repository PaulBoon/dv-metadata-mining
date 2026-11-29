import gzip
import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
import yaml

from harvesting import oai_pmh
from orchestration import targets
from orchestration.config import load_config
from orchestration.layout import RepositoryDir
from orchestration.targets import IngestResult
from orchestration.workflow import Workflow, WorkflowError

OAI = (
    '<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListIdentifiers>{}</ListIdentifiers></OAI-PMH>'
)
EMPTY = '<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><error code="noRecordsMatch"/></OAI-PMH>'
A_FILE = "doi_10.1_A.dataverse_json.json"
B_FILE = "doi_10.1_B.dataverse_json.json"
C_FILE = "doi_10.1_C.dataverse_json.json"
T0 = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


class FakeDataverse:
    """A Dataverse with an OAI-PMH endpoint and an export API, on localhost."""

    def __init__(self):
        self.datasets = {}  # pid -> (datestamp, version)
        self.broken = set()  # pids whose export fails
        self.oai_requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                url = urlparse(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                if url.path == "/oai":
                    outer.oai_requests.append(query)
                    body, content_type = outer.identifiers(query.get("from")), "text/xml"
                elif pid := query.get("persistentId"):
                    if pid in outer.broken:
                        self.send_error(404)
                        return
                    body = json.dumps({"pid": pid, "version": outer.datasets[pid][1]})
                    content_type = "application/json"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.end_headers()
                self.wfile.write(body.encode())

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def identifiers(self, from_date):
        headers = "".join(
            f"<header><identifier>{pid}</identifier><datestamp>{stamp}</datestamp></header>"
            for pid, (stamp, _) in sorted(self.datasets.items())
            if not from_date or stamp >= from_date
        )
        return OAI.format(headers) if headers else EMPTY

    def publish(self, pid, stamp, version=1):
        self.datasets[pid] = (stamp, version)


@pytest.fixture
def dataverse():
    server = FakeDataverse()
    yield server
    server.server.shutdown()


@pytest.fixture
def ingested(monkeypatch):
    """Replace the target ingesters; records (target, file names) of every ingest."""
    calls = []

    def fake(name):
        def ingest(settings, repository, metadata_dir, files):
            calls.append((name, sorted(f.name for f in files)))
            return IngestResult(ingested=len(files))

        return ingest

    monkeypatch.setattr(targets, "INGESTERS", {"mongo": fake("mongo"), "elastic": fake("elastic")})
    return calls


def make_config(tmp_path, dataverse, **repository):
    (tmp_path / "config.yml").write_text(
        yaml.safe_dump(
            {
                "targets": {"mongo": {}, "elastic": {}},
                "repositories": [{"url": dataverse.url, "name": "repo", **repository}],
            }
        )
    )
    return load_config(tmp_path / "config.yml")


def workflow_for(config, now, log=None):
    return Workflow(config, config.repositories["repo"], clock=lambda: now, log=log or (lambda m: None))


def metadata(tmp_path):
    return {p.name: json.loads(p.read_text()) for p in sorted((tmp_path / "repositories/repo/metadata").iterdir())}


def test_init_harvests_merges_and_ingests(tmp_path, dataverse, ingested):
    dataverse.publish("doi:10.1/A", "2026-11-01T00:00:00Z")
    dataverse.publish("doi:10.1/B", "2026-11-02T00:00:00Z")
    config = make_config(tmp_path, dataverse)

    run = workflow_for(config, T0).init()

    repo = tmp_path / "repositories/repo"
    assert sorted(metadata(tmp_path)) == [A_FILE, B_FILE]
    assert (repo / "identifiers.txt").read_text() == "doi:10.1/A\ndoi:10.1/B\n"
    assert run.directory == repo / "runs/dataverse_json_20261129T120000Z"
    assert (run.directory / "identifiers.txt").read_text() == "doi:10.1/A\ndoi:10.1/B\n"
    assert list(run.metadata_dir.iterdir()) == []  # merged files are moved out
    assert run.state.complete and run.state.from_date is None
    assert dataverse.oai_requests[0].get("from") is None
    assert ingested == [("mongo", [A_FILE, B_FILE]), ("elastic", [A_FILE, B_FILE])]


def test_update_harvests_only_changes_and_replaces_files(tmp_path, dataverse, ingested):
    dataverse.publish("doi:10.1/A", "2026-11-01T00:00:00Z")
    dataverse.publish("doi:10.1/B", "2026-11-02T00:00:00Z")
    config = make_config(tmp_path, dataverse, overlap_minutes=30)
    workflow_for(config, T0).init()
    ingested.clear()

    dataverse.publish("doi:10.1/B", "2026-11-29T12:10:00Z", version=2)
    dataverse.publish("doi:10.1/C", "2026-11-29T12:20:00Z")
    run = workflow_for(config, T0 + timedelta(days=1)).update()

    assert dataverse.oai_requests[-1]["from"] == "2026-11-29T11:30:00Z"  # previous start minus overlap
    assert run.state.from_date == T0 - timedelta(minutes=30)
    assert (run.directory / "identifiers.txt").read_text() == "doi:10.1/B\ndoi:10.1/C\n"
    assert metadata(tmp_path)[B_FILE]["version"] == 2
    assert metadata(tmp_path)[A_FILE]["version"] == 1
    assert (tmp_path / "repositories/repo/identifiers.txt").read_text() == "doi:10.1/A\ndoi:10.1/B\ndoi:10.1/C\n"
    assert ingested == [("mongo", [B_FILE, C_FILE]), ("elastic", [B_FILE, C_FILE])]


def test_update_without_changes_still_completes(tmp_path, dataverse, ingested):
    dataverse.publish("doi:10.1/A", "2026-11-01T00:00:00Z")
    config = make_config(tmp_path, dataverse)
    workflow_for(config, T0).init()
    ingested.clear()

    run = workflow_for(config, T0 + timedelta(days=1)).update()
    assert run.state.complete
    assert (run.directory / "identifiers.txt").read_text() == ""
    assert ingested == []


def test_init_twice_and_update_before_init_are_refused(tmp_path, dataverse, ingested):
    dataverse.publish("doi:10.1/A", "2026-11-01T00:00:00Z")
    config = make_config(tmp_path, dataverse)
    with pytest.raises(WorkflowError, match="run init first"):
        workflow_for(config, T0).update()
    workflow_for(config, T0).init()
    with pytest.raises(WorkflowError, match="already initialized"):
        workflow_for(config, T0 + timedelta(days=1)).init()
    workflow_for(config, T0 + timedelta(days=1)).init(force=True)


def test_failed_exports_stop_the_run_and_resume_retries_only_those(tmp_path, dataverse, ingested):
    dataverse.publish("doi:10.1/A", "2026-11-01T00:00:00Z")
    dataverse.publish("doi:10.1/B", "2026-11-02T00:00:00Z")
    dataverse.broken.add("doi:10.1/B")
    config = make_config(tmp_path, dataverse)

    with pytest.raises(WorkflowError, match="1 of 2 datasets failed"):
        workflow_for(config, T0).init()
    layout = RepositoryDir(tmp_path / "repositories/repo", "dataverse_json")
    run = layout.unfinished_run()
    assert not run.state.complete and run.state.stages == ["identifiers"]
    assert run.state.failures[0]["pid"] == "doi:10.1/B"
    assert (run.metadata_dir / A_FILE).exists()  # kept, and not requested again on resume
    assert ingested == []

    dataverse.broken.clear()
    requests_before = len(dataverse.oai_requests)
    resumed = workflow_for(config, T0 + timedelta(hours=1)).init()

    assert resumed.directory == run.directory  # same run, not a new one
    assert len(dataverse.oai_requests) == requests_before  # identifiers were not listed again
    assert resumed.state.complete and resumed.state.failures == []
    assert sorted(metadata(tmp_path)) == [A_FILE, B_FILE]


def test_accept_failures_completes_without_the_failed_datasets(tmp_path, dataverse, ingested):
    dataverse.publish("doi:10.1/A", "2026-11-01T00:00:00Z")
    dataverse.publish("doi:10.1/B", "2026-11-02T00:00:00Z")
    dataverse.broken.add("doi:10.1/B")
    config = make_config(tmp_path, dataverse)

    run = workflow_for(config, T0).init(accept_failures=True)

    assert run.state.complete and [f["pid"] for f in run.state.failures] == ["doi:10.1/B"]
    assert (tmp_path / "repositories/repo/identifiers.txt").read_text() == "doi:10.1/A\n"
    assert ingested[0] == ("mongo", [A_FILE])


def test_failed_ingest_resumes_at_that_target(tmp_path, dataverse, monkeypatch):
    dataverse.publish("doi:10.1/A", "2026-11-01T00:00:00Z")
    config = make_config(tmp_path, dataverse)
    calls = []
    outcomes = iter([IngestResult(ingested=0, failed=1, messages=["boom"]), IngestResult(ingested=1)])
    monkeypatch.setattr(
        targets,
        "INGESTERS",
        {
            "mongo": lambda *args: calls.append("mongo") or IngestResult(ingested=1),
            "elastic": lambda *args: calls.append("elastic") or next(outcomes),
        },
    )

    with pytest.raises(WorkflowError, match="elastic: 1 failures"):
        workflow_for(config, T0).init()
    workflow_for(config, T0 + timedelta(hours=1)).init()

    assert calls == ["mongo", "elastic", "elastic"]  # mongo is not ingested again


def test_ingester_exceptions_become_workflow_errors(tmp_path, dataverse, monkeypatch):
    dataverse.publish("doi:10.1/A", "2026-11-01T00:00:00Z")
    config = make_config(tmp_path, dataverse, targets=["mongo"])

    def unreachable(*args):
        raise ConnectionError("connection refused")

    monkeypatch.setattr(targets, "INGESTERS", {"mongo": unreachable})
    with pytest.raises(WorkflowError, match="mongo: ingesting failed: connection refused"):
        workflow_for(config, T0).init()


def test_unreachable_oai_endpoint_is_a_workflow_error(tmp_path, dataverse, ingested, monkeypatch):
    monkeypatch.setattr(oai_pmh, "MAX_RETRIES", 0)  # no backoff pauses
    config = make_config(tmp_path, dataverse)
    dataverse.server.shutdown()
    dataverse.server.server_close()
    with pytest.raises(WorkflowError, match="listing identifiers failed"):
        workflow_for(config, T0).init()


def test_keep_replaced_stores_old_versions_gzipped(tmp_path, dataverse, ingested):
    dataverse.publish("doi:10.1/A", "2026-11-01T00:00:00Z")
    config = make_config(tmp_path, dataverse, keep_replaced=True)
    workflow_for(config, T0).init()
    dataverse.publish("doi:10.1/A", "2026-11-29T12:10:00Z", version=2)
    run = workflow_for(config, T0 + timedelta(days=1)).update()

    old = gzip.open(run.replaced_dir / (A_FILE + ".gz")).read()
    assert json.loads(old)["version"] == 1
    assert metadata(tmp_path)[A_FILE]["version"] == 2


def test_ingest_ingests_everything_into_the_chosen_target(tmp_path, dataverse, ingested):
    dataverse.publish("doi:10.1/A", "2026-11-01T00:00:00Z")
    dataverse.publish("doi:10.1/B", "2026-11-02T00:00:00Z")
    config = make_config(tmp_path, dataverse)
    workflow_for(config, T0).init()
    ingested.clear()

    workflow_for(config, T0).ingest(["elastic"])
    assert ingested == [("elastic", [A_FILE, B_FILE])]


def test_status_and_progress_messages(tmp_path, dataverse, ingested):
    dataverse.publish("doi:10.1/A", "2026-11-01T00:00:00Z")
    config = make_config(tmp_path, dataverse)
    assert workflow_for(config, T0).status()["datasets"] == 0

    messages = []
    workflow_for(config, T0, log=messages.append).init()
    assert messages[0].startswith("[repo] starting full harvest")
    assert any("1 identifiers" in m for m in messages)

    status = workflow_for(config, T0).status()
    assert status["datasets"] == 1
    assert status["last_complete_run"] == "dataverse_json_20261129T120000Z"
    assert status["unfinished_run"] is None

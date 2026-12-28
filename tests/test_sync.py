"""Tests for the mirror sync, with Zenodo mocked by httpx."""

import hashlib
import json
import subprocess

import httpx
import pytest
from click.testing import CliRunner
from nipoppy_pipeline_tools.schemas.mirror import MirrorIndex
from nipoppy_pipeline_tools.zenodo import ZenodoClient

from pipeline_store_mirror import cli
from pipeline_store_mirror.sync import SyncError, sync


class FakeZenodo:
    """Zenodo records and file contents served through httpx.MockTransport."""

    def __init__(self):
        self.records = {}
        self.contents = {}
        self.downloads = []
        self.user_agents = []

    def publish(self, record_id, concept_id, version="1.0.0", communities=()):
        files = {
            "config.json": json.dumps(
                {
                    "NAME": "Tool",
                    "VERSION": version,
                    "PIPELINE_TYPE": "processing",
                    "SCHEMA_VERSION": "1",
                }
            ).encode(),
            "descriptor.json": f'{{"record": "{record_id}"}}'.encode(),
        }
        self.contents[str(record_id)] = files
        self.records[str(record_id)] = {
            "id": int(record_id),
            "conceptrecid": str(concept_id),
            "doi": f"10.5281/zenodo.{record_id}",
            "metadata": {
                "title": f"tool-{version}",
                "keywords": [
                    "Nipoppy",
                    "pipeline_type:processing",
                    "pipeline_name:tool",
                    f"pipeline_version:{version}",
                    "schema_version:1",
                ],
                "communities": [{"id": c} for c in communities],
            },
            "files": [
                {
                    "key": key,
                    "size": len(content),
                    "checksum": "md5:" + hashlib.md5(content).hexdigest(),
                }
                for key, content in files.items()
            ],
            "stats": {"downloads": 0},
            "links": {"self": f"https://zenodo.org/api/records/{record_id}"},
        }
        return self.records[str(record_id)]

    def handler(self, request):
        self.user_agents.append(request.headers["user-agent"])
        parts = request.url.path.removeprefix("/api/").split("/")
        if parts == ["records"]:
            size = int(request.url.params["size"])
            page = int(request.url.params["page"])
            hits = sorted(self.records.values(), key=lambda r: r["id"])
            return httpx.Response(
                200,
                json={
                    "hits": {
                        "hits": hits[(page - 1) * size : page * size],
                        "total": len(hits),
                    }
                },
            )
        if len(parts) == 2 and parts[1] in self.records:
            return httpx.Response(200, json=self.records[parts[1]])
        if len(parts) == 5 and parts[2] == "files":
            self.downloads.append((parts[1], parts[3]))
            return httpx.Response(200, content=self.contents[parts[1]][parts[3]])
        return httpx.Response(404, json={"message": "not found"})

    def client(self):
        client = ZenodoClient()
        client.client = httpx.Client(
            base_url=client.api_endpoint, transport=httpx.MockTransport(self.handler)
        )
        return client


def snapshot(root):
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git" not in p.parts
    }


@pytest.fixture
def zenodo():
    fake = FakeZenodo()
    fake.publish(11, 10, "1.0.0", communities=["nipoppy"])
    fake.publish(21, 20, "2.0.0")
    return fake


class TestIdempotence:
    def test_unchanged_rerun_writes_nothing(self, tmp_path, zenodo):
        sync(tmp_path, zenodo.client())
        before = snapshot(tmp_path)
        zenodo.downloads.clear()

        result = sync(tmp_path, zenodo.client())

        assert not result.changed
        assert zenodo.downloads == []
        assert snapshot(tmp_path) == before

    def test_volatile_fields_ignored(self, tmp_path, zenodo):
        sync(tmp_path, zenodo.client())
        before = snapshot(tmp_path)
        zenodo.records["11"]["stats"] = {"downloads": 999}
        zenodo.records["11"]["links"] = {"self": "elsewhere"}

        assert not sync(tmp_path, zenodo.client()).changed
        assert snapshot(tmp_path) == before

    def test_community_order_ignored(self, tmp_path, zenodo):
        zenodo.records["11"]["metadata"]["communities"] = [
            {"id": "nipoppy"},
            {"id": "lab"},
        ]
        sync(tmp_path, zenodo.client())
        before = snapshot(tmp_path)
        written = json.loads(before["records/10/11/zenodo-record.json"])
        assert written["metadata"]["communities"] == [{"id": "lab"}, {"id": "nipoppy"}]
        zenodo.records["11"]["metadata"]["communities"].reverse()

        assert not sync(tmp_path, zenodo.client()).changed
        assert snapshot(tmp_path) == before


class TestDryRun:
    def test_dry_run_writes_nothing(self, tmp_path, zenodo):
        result = sync(tmp_path, zenodo.client(), dry_run=True)
        assert result.new_record_ids == ["11", "21"]
        assert result.index_changed
        assert zenodo.downloads == []
        assert list(tmp_path.iterdir()) == []


class TestSyncRecords:
    def test_new_versions(self, tmp_path, zenodo):
        result = sync(tmp_path, zenodo.client())

        assert result.new_record_ids == ["11", "21"]
        files = tmp_path / "records/10/11/files"
        assert (
            files.joinpath("config.json").read_bytes()
            == zenodo.contents["11"]["config.json"]
        )
        record = json.loads((tmp_path / "records/10/11/zenodo-record.json").read_text())
        assert "stats" not in record and "links" not in record
        assert record["doi"] == "10.5281/zenodo.11"

        index = MirrorIndex.read(tmp_path / "index.json")
        assert [e.concept_id for e in index.concepts] == ["10", "20"]
        entry = index.concepts[0]
        assert entry.latest_record_id == "11"
        assert entry.path == "records/10/11/files"
        assert entry.in_nipoppy_community
        assert not index.concepts[1].in_nipoppy_community
        # From config.json, not the keyword, which Nipoppy lowercases to "tool".
        assert (entry.pipeline_type, entry.pipeline_name, entry.pipeline_version) == (
            "processing",
            "Tool",
            "1.0.0",
        )
        assert entry.config_schema_version == "1"
        assert [f.key for f in entry.files] == ["config.json", "descriptor.json"]
        assert entry.record_ids == ["11"]

        # A new version of an existing concept.
        zenodo.publish(12, 10, "1.0.0", communities=["nipoppy"])
        zenodo.downloads.clear()
        result = sync(tmp_path, zenodo.client())
        assert result.new_record_ids == ["12"]
        assert {r for r, _ in zenodo.downloads} == {"12"}
        entry = MirrorIndex.read(tmp_path / "index.json").concepts[0]
        assert entry.latest_record_id == "12"
        assert entry.record_ids == ["11", "12"]
        assert entry.path == "records/10/12/files"

    def test_metadata_update(self, tmp_path, zenodo):
        sync(tmp_path, zenodo.client())
        files_before = snapshot(tmp_path / "records/20/21/files")
        zenodo.records["21"]["metadata"]["communities"] = [{"id": "nipoppy"}]

        result = sync(tmp_path, zenodo.client())

        assert result.updated_record_ids == ["21"]
        assert result.new_record_ids == []
        record = json.loads((tmp_path / "records/20/21/zenodo-record.json").read_text())
        assert record["metadata"]["communities"] == [{"id": "nipoppy"}]
        assert snapshot(tmp_path / "records/20/21/files") == files_before
        assert (
            MirrorIndex.read(tmp_path / "index.json").concepts[1].in_nipoppy_community
        )

    def test_removed_record(self, tmp_path, zenodo):
        zenodo.publish(12, 10, "1.0.0")
        sync(tmp_path, zenodo.client())
        del zenodo.records["12"]
        del zenodo.records["21"]

        result = sync(tmp_path, zenodo.client())

        assert sorted(result.removed_record_ids) == ["12", "21"]
        assert (tmp_path / "records/10/12/files/config.json").exists()
        assert (tmp_path / "records/20/21/files/config.json").exists()
        concepts = MirrorIndex.read(tmp_path / "index.json").concepts
        assert concepts[0].latest_record_id == "11"
        assert concepts[0].record_ids == ["11"]
        assert concepts[0].removed_record_ids == ["12"]
        assert concepts[1].latest_record_id == "21"
        assert concepts[1].record_ids == []
        assert concepts[1].removed_record_ids == ["21"]

        # Already marked: nothing changes on the next run.
        assert not sync(tmp_path, zenodo.client()).changed

    def test_empty_search_refused(self, tmp_path, zenodo):
        sync(tmp_path, zenodo.client())
        zenodo.records.clear()
        with pytest.raises(SyncError):
            sync(tmp_path, zenodo.client())

    def test_limit(self, tmp_path, zenodo):
        result = sync(tmp_path, zenodo.client(), limit=1)
        assert result.new_record_ids == ["11"]
        assert result.skipped_concept_ids == ["20"]
        index = MirrorIndex.read(tmp_path / "index.json")
        assert [e.concept_id for e in index.concepts] == ["10"]

    def test_failed_download_leaves_no_files(self, tmp_path, zenodo):
        zenodo.contents["21"]["config.json"] = b"corrupted"
        result = sync(tmp_path, zenodo.client())
        assert result.failed_record_ids == ["21"]
        assert not (tmp_path / "records/20/21/files").exists()
        assert not (tmp_path / "records/20/21/.files.partial").exists()
        concepts = MirrorIndex.read(tmp_path / "index.json").concepts
        assert [e.concept_id for e in concepts] == ["10"]


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout


class TestCommit:
    def test_commit(self, tmp_path, zenodo):
        git(tmp_path, "init", "-q")
        git(tmp_path, "config", "user.email", "test@example.com")
        git(tmp_path, "config", "user.name", "test")
        git(tmp_path, "commit", "-q", "--allow-empty", "-m", "init")

        sync(tmp_path, zenodo.client(), commit=True)

        log = git(tmp_path, "log", "--format=%B%x00").split("\x00")
        messages = [m.strip() for m in log if m.strip()]
        assert messages[0] == "Update mirror index and record metadata"
        assert messages[1].startswith("Mirror Zenodo record 21 (Tool 2.0.0)")
        assert "DOI: 10.5281/zenodo.21" in messages[1]
        assert messages[2].startswith("Mirror Zenodo record 11 (Tool 1.0.0)")
        assert git(tmp_path, "status", "--porcelain") == ""

        # Version commits hold only the record directory.
        files = git(tmp_path, "show", "--name-only", "--format=", "HEAD~1").split()
        assert all(f.startswith("records/20/21/") for f in files)

        # Nothing to commit on an unchanged rerun.
        sync(tmp_path, zenodo.client(), commit=True)
        assert len(git(tmp_path, "log", "--format=%H").split()) == 4


class TestCli:
    def test_cli(self, tmp_path, zenodo, monkeypatch):
        monkeypatch.setattr(cli, "ZenodoClient", lambda **kwargs: zenodo.client())
        result = CliRunner().invoke(cli.main, [str(tmp_path / "mirror"), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "Would add 2 new versions" in result.output
        assert not (tmp_path / "mirror").exists()

        result = CliRunner().invoke(
            cli.main, [str(tmp_path / "mirror"), "--limit", "1"]
        )
        assert result.exit_code == 0, result.output
        assert (tmp_path / "mirror/index.json").exists()
        assert zenodo.user_agents
        assert set(zenodo.user_agents) == {cli.USER_AGENT}

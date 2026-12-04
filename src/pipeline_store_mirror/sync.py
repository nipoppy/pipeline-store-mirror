"""Sync the mirror with every version of every Nipoppy record on Zenodo."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from nipoppy.utils.utils import load_json
from nipoppy_pipeline_tools.bundle import CONFIG_FILENAME, Bundle
from nipoppy_pipeline_tools.schemas.mirror import (
    FILES_DIRNAME,
    INDEX_FILENAME,
    RECORD_FILENAME,
    IndexEntry,
    MirroredFile,
    MirrorIndex,
    files_dir,
    record_dir,
    strip_volatile_fields,
)
from nipoppy_pipeline_tools.zenodo import (
    NIPOPPY_COMMUNITY,
    NIPOPPY_KEYWORD,
    ZenodoClient,
    get_communities,
    get_file_checksums,
)

logger = logging.getLogger(__name__)

# Files are downloaded here first, so ``files/`` only ever holds complete downloads.
_PARTIAL_DIRNAME = ".files.partial"


class SyncError(Exception):
    """The sync can't continue safely."""


@dataclass
class SyncResult:
    """What a sync changed, or would change with ``dry_run``."""

    new_record_ids: list[str] = field(default_factory=list)
    updated_record_ids: list[str] = field(default_factory=list)
    removed_record_ids: list[str] = field(default_factory=list)
    failed_record_ids: list[str] = field(default_factory=list)
    skipped_concept_ids: list[str] = field(default_factory=list)
    index_changed: bool = False

    @property
    def changed(self) -> bool:
        """Whether the sync changed anything in the mirror."""
        return bool(
            self.new_record_ids
            or self.updated_record_ids
            or self.removed_record_ids
            or self.index_changed
        )


def sync(
    root: Path,
    client: ZenodoClient,
    dry_run: bool = False,
    limit: int | None = None,
    commit: bool = False,
    community: str = NIPOPPY_COMMUNITY,
) -> SyncResult:
    """Mirror every version of every Nipoppy record on Zenodo into ``root``.

    Parameters
    ----------
    root : Path
        Mirror repo root.
    client : ZenodoClient
        Zenodo client.
    dry_run : bool
        Report what would change without downloading or writing anything.
    limit : int | None
        Largest number of concepts to download new versions for.
    commit : bool
        Commit each new version, then the index and metadata updates, with git.
    community : str
        Slug of the community recorded as ``in_nipoppy_community``.

    Returns
    -------
    SyncResult
        Record ids and concept ids that were (or would be) changed.

    Raises
    ------
    SyncError
        Zenodo returned no records although the mirror has some.
    """
    root = Path(root)
    result = SyncResult()

    records = client.search_all_records(keywords=[NIPOPPY_KEYWORD])
    mirrored = _mirrored_record_ids(root)
    if not records and mirrored:
        raise SyncError(
            "Zenodo returned no Nipoppy records; not marking the mirror as removed"
        )

    live: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        live[str(record["conceptrecid"])].append(record)

    # New versions, by concept.
    pending = {
        concept_id: [r for r in versions if str(r["id"]) not in mirrored[concept_id]]
        for concept_id, versions in live.items()
    }
    pending = {c: v for c, v in pending.items() if v}
    concept_ids = sorted(pending, key=int)
    if limit is not None:
        result.skipped_concept_ids = concept_ids[limit:]
        concept_ids = concept_ids[:limit]

    for concept_id in concept_ids:
        for record in pending[concept_id]:
            record_id = str(record["id"])
            if not dry_run:
                try:
                    _add_version(root, client, record)
                except Exception as error:
                    logger.error(f"Failed to mirror Zenodo record {record_id}: {error}")
                    result.failed_record_ids.append(record_id)
                    continue
                if commit:
                    _commit_version(root, record)
            logger.info(f"New version: Zenodo record {record_id}, concept {concept_id}")
            mirrored[concept_id].add(record_id)
            result.new_record_ids.append(record_id)

    # Metadata of versions that were already mirrored.
    for concept_id, versions in live.items():
        for record in versions:
            record_id = str(record["id"])
            if record_id in result.new_record_ids:
                continue
            if record_id not in mirrored[concept_id]:
                continue
            if _write_record_json(root, record, dry_run):
                logger.info(f"Updated metadata of Zenodo record {record_id}")
                result.updated_record_ids.append(record_id)

    previous = _read_index(root)
    entries = _index_entries(root, live, mirrored, previous, community)
    for entry in entries:
        old = previous.get(entry.concept_id)
        old_removed = set(old.removed_record_ids) if old else set()
        result.removed_record_ids += [
            r for r in entry.removed_record_ids if r not in old_removed
        ]
    for record_id in result.removed_record_ids:
        logger.info(f"Zenodo record {record_id} is no longer on Zenodo")

    old_concepts = [e.model_dump() for e in previous.values()]
    result.index_changed = old_concepts != [e.model_dump() for e in entries]
    if result.index_changed and not dry_run:
        index = MirrorIndex(
            generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            concepts=entries,
        )
        _write_json(root / INDEX_FILENAME, index.model_dump())

    if commit and not dry_run:
        _commit_all(root, "Update mirror index and record metadata")
    return result


def _mirrored_record_ids(root: Path) -> defaultdict[str, set[str]]:
    """Return the record ids with a ``files/`` directory in the mirror, by concept."""
    mirrored: defaultdict[str, set[str]] = defaultdict(set)
    for path in (root / "records").glob(f"*/*/{FILES_DIRNAME}"):
        if path.is_dir():
            mirrored[path.parent.parent.name].add(path.parent.name)
    return mirrored


def _add_version(root: Path, client: ZenodoClient, record: dict) -> None:
    """Download the files of ``record`` and write its record JSON."""
    concept_id, record_id = str(record["conceptrecid"]), str(record["id"])
    partial = root / record_dir(concept_id, record_id) / _PARTIAL_DIRNAME
    shutil.rmtree(partial, ignore_errors=True)
    try:
        client.download_record_files(record_id, partial)
    except Exception:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    partial.rename(root / files_dir(concept_id, record_id))
    _write_record_json(root, record, dry_run=False)


def _write_record_json(root: Path, record: dict, dry_run: bool) -> bool:
    """Write the record JSON of ``record`` if it changed; return whether it did."""
    path = (
        root
        / record_dir(str(record["conceptrecid"]), str(record["id"]))
        / RECORD_FILENAME
    )
    data = _stable_record(record)
    if path.exists() and json.loads(path.read_text()) == data:
        return False
    if not dry_run:
        _write_json(path, data)
    return True


def _stable_record(record: dict) -> dict:
    """Return ``record`` without volatile fields and with its communities sorted."""
    data = strip_volatile_fields(record)
    metadata = data.get("metadata")
    if isinstance(metadata, dict) and isinstance(metadata.get("communities"), list):
        # Zenodo lists a record's communities in no fixed order.
        data["metadata"] = {
            **metadata,
            "communities": sorted(
                metadata["communities"], key=lambda c: str(c.get("id", ""))
            ),
        }
    return data


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _read_index(root: Path) -> dict[str, IndexEntry]:
    """Return the entries of the mirror's ``index.json`` by concept id."""
    path = root / INDEX_FILENAME
    if not path.exists():
        return {}
    return {e.concept_id: e for e in MirrorIndex.read(path).concepts}


def _index_entries(
    root: Path,
    live: dict[str, list[dict]],
    mirrored: dict[str, set[str]],
    previous: dict[str, IndexEntry],
    community: str,
) -> list[IndexEntry]:
    """Return the index entries, sorted by concept id.

    A concept whose latest version on Zenodo isn't mirrored keeps its previous
    entry, if it has one.
    """
    entries = []
    for concept_id in sorted(set(live) | set(mirrored), key=int):
        live_ids = [str(r["id"]) for r in live.get(concept_id, [])]
        mirrored_ids = mirrored.get(concept_id, set())
        removed_ids = sorted(mirrored_ids - set(live_ids), key=int)
        if live_ids:
            latest_id = live_ids[-1]
            if latest_id not in mirrored_ids:
                if concept_id in previous:
                    entries.append(previous[concept_id])
                continue
            latest = live[concept_id][-1]
        elif removed_ids:
            latest_id = removed_ids[-1]
            latest = json.loads(
                (root / record_dir(concept_id, latest_id) / RECORD_FILENAME).read_text()
            )
        else:
            continue
        entries.append(
            _index_entry(root, concept_id, latest_id, latest, live_ids, community)
        )
        entries[-1].removed_record_ids = removed_ids
    return entries


def _index_entry(
    root: Path,
    concept_id: str,
    record_id: str,
    record: dict,
    record_ids: list[str],
    community: str,
) -> IndexEntry:
    """Return the index entry of a concept whose latest version is ``record``."""
    path = files_dir(concept_id, record_id)
    # The files are missing only in a dry run, before the version is downloaded.
    bundle = Bundle.from_dir(root / path) if (root / path).is_dir() else None
    pipeline_type = bundle.pipeline_type if bundle else None
    return IndexEntry(
        concept_id=concept_id,
        latest_record_id=record_id,
        pipeline_type=pipeline_type.value if pipeline_type else None,
        pipeline_name=(bundle.pipeline_name if bundle else None) or None,
        pipeline_version=(bundle.pipeline_version if bundle else None) or None,
        config_schema_version=_config_schema_version(root / path),
        in_nipoppy_community=community in get_communities(record),
        path=path.as_posix(),
        files=[
            MirroredFile(key=key, size=size, md5=md5)
            for key, (size, md5) in sorted(get_file_checksums(record).items())
        ],
        record_ids=record_ids,
    )


def _config_schema_version(path: Path) -> str | None:
    """Return the SCHEMA_VERSION in the ``config.json`` in ``path``, if any."""
    try:
        config = load_json(path / CONFIG_FILENAME, allow_json5=True)
    except (OSError, ValueError):
        return None
    value = config.get("SCHEMA_VERSION") if isinstance(config, dict) else None
    return str(value) if value is not None else None


def _git(root: Path, *args: str, check: bool = True) -> int:
    """Run git in ``root`` and return its exit code."""
    process = subprocess.run(
        ["git", "-C", str(root), *args], check=check, capture_output=True, text=True
    )
    return process.returncode


def _commit_version(root: Path, record: dict) -> None:
    """Commit the directory of a newly mirrored version."""
    concept_id, record_id = str(record["conceptrecid"]), str(record["id"])
    bundle = Bundle.from_dir(root / files_dir(concept_id, record_id))
    pipeline = " ".join(v for v in (bundle.pipeline_name, bundle.pipeline_version) if v)
    title = f"Mirror Zenodo record {record_id}" + (f" ({pipeline})" if pipeline else "")
    message = f"{title}\n\nDOI: {record.get('doi')}\nConcept: {concept_id}"
    path = record_dir(concept_id, record_id).as_posix()
    _git(root, "add", "--", path)
    _git(root, "commit", "-q", "-m", message, "--", path)


def _commit_all(root: Path, message: str) -> None:
    """Commit every change to the index and record directories, if any."""
    paths = [p for p in ("records", INDEX_FILENAME) if (root / p).exists()]
    if not paths:
        return
    _git(root, "add", "--", *paths)
    if _git(root, "diff", "--cached", "--quiet", "--", *paths, check=False):
        _git(root, "commit", "-q", "-m", message, "--", *paths)

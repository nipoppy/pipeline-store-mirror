"""Command-line entry point of the mirror sync."""

from __future__ import annotations

import logging
import sys
from importlib.metadata import version
from pathlib import Path

import click
from nipoppy.zenodo_api import ZenodoAPIError
from nipoppy_pipeline_tools.zenodo import NIPOPPY_COMMUNITY, ZenodoClient

from pipeline_store_mirror.sync import SyncError, sync

# Zenodo blocks some User-Agent strings (e.g., "python-httpx/0.28.1")
USER_AGENT = (
    f"nipoppy-pipeline-store-mirror/{version('pipeline-store-mirror')} "
    "(+https://github.com/nipoppy/pipeline-store-mirror)"
)


@click.command(context_settings={"show_default": True})
@click.argument(
    "target",
    type=click.Path(file_okay=False, path_type=Path),
    default=".",
)
@click.option(
    "--sandbox", is_flag=True, help="Read sandbox.zenodo.org instead of zenodo.org."
)
@click.option(
    "--dry-run", is_flag=True, help="Report what would change without writing."
)
@click.option(
    "--limit",
    type=click.IntRange(min=0),
    show_default="no limit",
    help="Download new versions of at most this many records (counting all versions of a record as one).",  # noqa: E501
)
@click.option(
    "--commit",
    is_flag=True,
    help="Commit with git: one commit per new version, then one for index.json and metadata updates.",  # noqa: E501
)
@click.option(
    "--community",
    default=NIPOPPY_COMMUNITY,
    help="Zenodo community whose records are flagged in_nipoppy_community in index.json.",  # noqa: E501
)
@click.option("--verbose", "-v", is_flag=True, help="Log debug messages.")
def main(
    target: Path,
    sandbox: bool,
    dry_run: bool,
    limit: int | None,
    commit: bool,
    community: str,
    verbose: bool,
) -> None:
    """Mirror every Nipoppy record on Zenodo into the TARGET directory.

    Downloads every version of every record with the Nipoppy keyword into
    records/<concept id>/<record id>/files/, with Zenodo's record metadata in
    zenodo-record.json, and updates index.json. Only reads Zenodo's public API.
    TARGET defaults to the current directory.

    Exit codes: 0 on success, 1 if some versions failed to download, 2 on
    errors.
    """
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    if not verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)
    if not dry_run:
        target.mkdir(parents=True, exist_ok=True)
    try:
        # Nipoppy's default logger has its own handler and also propagates to the
        # root one, which would print every client message twice.
        client_logger = logging.getLogger("pipeline_store_mirror.zenodo")
        with ZenodoClient(
            sandbox=sandbox, timeout=60.0, logger=client_logger
        ) as client:
            client.client.headers.update({"User-Agent": USER_AGENT})
            result = sync(
                target,
                client,
                dry_run=dry_run,
                limit=limit,
                commit=commit,
                community=community,
            )
    except (SyncError, ZenodoAPIError) as error:
        click.echo(f"Error: {error}", err=True)
        sys.exit(2)

    prefix = "Would add" if dry_run else "Added"
    click.echo(f"{prefix} {len(result.new_record_ids)} new versions")
    click.echo(f"Updated metadata of {len(result.updated_record_ids)} versions")
    click.echo(f"Marked {len(result.removed_record_ids)} versions as removed")
    click.echo(f"Index {'changed' if result.index_changed else 'unchanged'}")
    if result.skipped_concept_ids:
        click.echo(f"Skipped {len(result.skipped_concept_ids)} concepts (--limit)")
    if result.failed_record_ids:
        click.echo(f"Failed: {', '.join(result.failed_record_ids)}", err=True)
        sys.exit(1)

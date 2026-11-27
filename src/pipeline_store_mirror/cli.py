"""Command-line entry point of the mirror sync."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import click
from nipoppy.zenodo_api import ZenodoAPIError
from nipoppy_pipeline_checks.zenodo import NIPOPPY_COMMUNITY, ZenodoClient

from pipeline_store_mirror.sync import SyncError, sync


@click.command()
@click.argument(
    "target",
    type=click.Path(file_okay=False, path_type=Path),
    default=".",
)
@click.option("--sandbox", is_flag=True, help="Use the Zenodo sandbox.")
@click.option(
    "--dry-run", is_flag=True, help="Report what would change without writing."
)
@click.option(
    "--limit",
    type=click.IntRange(min=0),
    help="Download new versions for at most this many concepts.",
)
@click.option(
    "--commit",
    is_flag=True,
    help="Commit each new version, then the index and metadata updates.",
)
@click.option(
    "--community",
    default=NIPOPPY_COMMUNITY,
    show_default=True,
    help="Zenodo community recorded as in_nipoppy_community.",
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
    """Mirror every Nipoppy record on Zenodo into the TARGET directory."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    if not verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)
    if not dry_run:
        target.mkdir(parents=True, exist_ok=True)
    try:
        with ZenodoClient(sandbox=sandbox, timeout=60.0) as client:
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

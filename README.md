# pipeline-store-mirror

Mirror for the [Nipoppy Zenodo pipeline store](https://zenodo.org/search?q=metadata.subjects.subject%3A"Nipoppy")

## Usage

The `sync` workflow runs daily and on demand.
It downloads every new version of every Zenodo record with the "Nipoppy" keyword into `records/<concept_id>/<record_id>/files/`, writes `zenodo-record.json` next to it, updates `index.json`, then commits and pushes.
Files in `files/` are never modified, so they match the MD5 checksums on Zenodo.

To run it locally (with [uv](https://docs.astral.sh/uv/)):

```console
uv sync
pipeline-store-mirror-sync /tmp/mirror --dry-run --limit 2
```

Options: `--dry-run` reports changes without writing, `--limit N` downloads new versions of at most N records, `--commit` commits the changes with git, and `--sandbox` uses the Zenodo sandbox.

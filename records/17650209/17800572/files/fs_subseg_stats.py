#!/usr/bin/env python
"""Extractor for FreeSurfer subsegmentation pipeline."""

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Optional, Union

import pandas as pd

MODE_SINGLE = "single"
MODE_MULTI = "multi"
DEFAULT_MODE = MODE_SINGLE

STATS_FILES = [
    "amygdalar-nuclei.lh.T1.v22.stats",
    "amygdalar-nuclei.rh.T1.v22.stats",
    "brainstem.v13.stats",
    "hipposubfields.lh.T1.v22.stats",
    "hipposubfields.rh.T1.v22.stats",
    "hypothalamic_subunits_volumes.v1.stats",
    "thalamic-nuclei.lh.v13.T1.stats",
    "thalamic-nuclei.rh.v13.T1.stats",
    "sbtiv.stats",
]

DEFAULT_SUB_COLNAME = "participant_id"
DEFAULT_SES_COLNAME = "session_id"
DEFAULT_SUB_PREFIX = "sub-"
DEFAULT_SES_PREFIX = "ses-"

RE_FS_VERSION = re.compile(r"[\d]\.[\d]\.[\d]")
FNAME_FS_VERSION = "build-stamp.txt"


def _print_error_and_exit(message: str):
    sys.exit(f"\nERROR: {message}\nStopping fs_subseg_stats\n")

def _print_warning(message: str, e: str):
    sys.stderr.write(f"\nWARNING: {message}: {e}\n")

def _get_fs_version(dpath, fname_version=FNAME_FS_VERSION, re_version=RE_FS_VERSION):
    """
    Search for a version file and extract FreeSurfer version from it.

    This assumes dpath only contains results from a single FreeSurfer version.
    Returns None if no version file is found or if the version could not be
    extracted.
    """
    fs_version = None
    for fpath in Path(dpath).rglob(fname_version):
        if fpath.is_file():
            if match := re_version.search(fpath.read_text()):
                fs_version = match.group()
                break
    return fs_version


def _get_subject_list(fs_subjects_dir: Union[str, os.PathLike]) -> list[str]:
    """Get a list of subjects in a FreeSurfer subjects directory."""
    subject_list = []
    for dpath in Path(fs_subjects_dir).iterdir():
        if dpath.name == "fsaverage":
            continue

        if dpath.is_symlink():
            if not dpath.resolve().exists():
                _print_error_and_exit(f"Found broken symlink: {dpath}")

        subject_list.append(dpath.name)

    if not subject_list:
        _print_error_and_exit(f"No subjects found in {fs_subjects_dir}")
    return subject_list


def _load_fs_stats_file(
    fpath_stats: Union[str, os.PathLike],
    struct_prefix: str,
) -> pd.DataFrame:
    """Load a FreeSurfer subsegmentation stats file into a pandas DataFrame.

    Parameters
    ----------
    fpath_stats : Union[str, os.PathLike]
        Path to the FreeSurfer subsegmentation stats file
    struct_prefix : str, optional
    Prefix to struct name

    Returns
    -------
    pd.DataFrame of shape (number of ROIs, 2)
    """
    try:
        df = pd.read_csv(fpath_stats, sep=r"\s+", engine="python", usecols=[3,4], names=["Volume_mm3","StructName"], header=0)
        df["StructName"] = struct_prefix + df["StructName"]
        return df
    except Exception as e:
        _print_warning("Subseg stats missing", e)
        return None


def _load_tiv_stats_file(
    fpath_stats: Union[str, os.PathLike]
) -> pd.DataFrame:
    """Load the SAMSEG intracranial volume stats file into a pandas DataFrame.

    Parameters
    ----------
    fpath_stats : Union[str, os.PathLike]
        Path to the FreeSurfer subsegmentation stats file

    Returns
    -------
    pd.DataFrame of shape (1, 2)
    """
    try:
        stats = pd.read_csv(fpath_stats).columns.values
        df = pd.DataFrame(data={"Volume_mm3": [float(stats[1])], "StructName": ["SAMSEG_ICV"]})
        return df
    except Exception as e:
        _print_warning("TIV stats missing", e)
        return None


def _get_df_subject(
    dpath_subject: Union[str, os.PathLike],
    with_icv: bool = False,
    ) -> pd.DataFrame:
    """Get a DataFrame with a single subject's stats.

    Parameters
    ----------
    dpath_subject : Union[str, os.PathLike]
        Path to the FreeSurfer subject directory.
    with_icv : bool, optional
        Whether or not to extract SAMSEG ICV measure.

    Returns
    -------
    pd.DataFrame of shape (total number of ROIs, 2)
    """
    data_for_df = {}
    for stat in STATS_FILES:
        if stat == "sbtiv.stats":
            if with_icv:
                fpath_stats = f"{dpath_subject}/samseg/{stat}"
                data_for_df[stat] = _load_tiv_stats_file(fpath_stats)
        else:
            fpath_stats = f"{dpath_subject}/stats/{stat}"
            if ".lh." in stat:
                struct_prefix = "Left_"
            elif ".rh." in stat:
                struct_prefix = "Right_"
            else:
                struct_prefix = ""
            data_for_df[stat] = _load_fs_stats_file(fpath_stats, struct_prefix)
    return pd.concat(data_for_df).reset_index(drop=True)


def run_single(
    subjects_dir_path: Union[str, os.PathLike],
    sub_colname: str = DEFAULT_SUB_COLNAME,
    sub_prefix: str = DEFAULT_SUB_PREFIX,
    with_icv: bool = False,
) -> pd.DataFrame:
    """Extract FreeSurfer subsegmentation statistics for a single session.

    Parameters
    ----------
    subjects_dir_path : Union[str, os.PathLike]
        Path to the FreeSurfer subjects directory.
    sub_colname : str, optional
        name of the column to use for the subject ID in the final output file.
    sub_prefix : str, optional
        Prefix to strip from the subject IDs.
    with_icv : bool, optional
        Whether or not to extract SAMSEG ICV measure.

    Returns
    -------
    pd.DataFrame of shape (number of subjects, total number of ROIs)
    """
    subjects_dir_path = Path(subjects_dir_path).resolve()
    subjects = _get_subject_list(subjects_dir_path)

    data_for_df = {}
    for subject in subjects:
        dpath_subject = f"{subjects_dir_path}/{subject}"
        df = _get_df_subject(dpath_subject, with_icv)
        data_for_df[subject.removeprefix(sub_prefix)] = df.set_index('StructName').T.reset_index(drop=True)
    return pd.concat(data_for_df, names=[sub_colname]).reset_index().drop(columns=['level_1'])


def run_multi(
    sessions_dir_path: Union[str, os.PathLike],
    sub_colname: str = DEFAULT_SUB_COLNAME,
    ses_colname: str = DEFAULT_SES_COLNAME,
    sub_prefix: str = DEFAULT_SUB_PREFIX,
    ses_prefix: str = DEFAULT_SES_PREFIX,
    with_icv: bool = False,
) -> tuple[pd.DataFrame, Optional[pd.DataFrame]]:
    """Extract FreeSurfer aseg/aparc statistics and QC metrics for multiple sessions.

    This function calls run_single for each session and concatenates the results
    with a session level in the index.

    Parameters
    ----------
    sessions_dir_path : Union[str, os.PathLike]
        Path containing multiple FreeSurfer subjects directories, one for each session.
    sub_colname : str, optional
        Passed to run_single.
    ses_colname : str, optional
        Passed to run_single.
    sub_prefix : str, optional
        Prefix to strip from the subject IDs in the final output file.
        Set as empty string to keep the original values.
    ses_prefix : str, optional
        Prefix to strip from the session IDs in the final output file.
        Set as empty string to keep the original values.
    with_icv : bool, optional
        Whether or not to extract SAMSEG ICV measure.

    Returns
    -------
    pd.DataFrame of shape (number of subject-session pairs, total number of ROIs)
    """
    sessions_dir_path = Path(sessions_dir_path)

    data_for_df = {}
    for dpath_session in sorted(sessions_dir_path.iterdir()):
        if not dpath_session.is_dir():
            continue

        session_id = dpath_session.name.removeprefix(ses_prefix)

        data_for_df[session_id] = run_single(
            subjects_dir_path=dpath_session,
            sub_colname=sub_colname,
            sub_prefix=sub_prefix,
            with_icv=with_icv,
        )

    return pd.concat(data_for_df, names=[ses_colname]).reset_index().drop(columns=['level_1'])


def run(
    input_dir_path: Union[str, os.PathLike],
    output_dir_path: Union[str, os.PathLike],
    mode: str = DEFAULT_MODE,
    sub_colname: str = DEFAULT_SUB_COLNAME,
    ses_colname: str = DEFAULT_SES_COLNAME,
    sub_prefix: str = DEFAULT_SUB_PREFIX,
    ses_prefix: str = DEFAULT_SES_PREFIX,
    with_icv: bool = False,
):
    """Extract FreeSurfer subsegmentation statistics into a single file.


    Parameters
    ----------
    input_dir_path : Union[str, os.PathLike]
        Path to input directory, which should be a FreeSurfer subjects directory if
        mode is "single" or a directory containing multiple FreeSurfer subjects
        directories if mode is "multi".
    output_dir_path : Union[str, os.PathLike]
        Path to the directory where output files will be created. Any existing file
        may be overwritten.
    mode : str
        See input_dir_path.
    sub_colname : str, optional
        Column name to use for the subject ID in the final output files.
    ses_colname : str, optional
        Column name to use for the session ID in the final output files.
    sub_prefix : str, optional
        Prefix to strip from the subject IDs in the final output files.
        Set as empty string to keep the original values.
    ses_prefix : str, optional
        Prefix to strip from the session IDs in the final output files.
        Set as empty string to keep the original values.
    with_icv : bool, optional
        Whether or not to extract SAMSEG ICV measure.
    """
    # single subjects directory (no sessions)
    if mode == MODE_SINGLE:
        df = run_single(
            subjects_dir_path=input_dir_path,
            sub_colname=sub_colname,
            sub_prefix=sub_prefix,
            with_icv=with_icv,
        )

    # multiple subjects directories (assumed to be sessions)
    elif mode == MODE_MULTI:
        df = run_multi(
            sessions_dir_path=input_dir_path,
            sub_colname=sub_colname,
            sub_prefix=sub_prefix,
            ses_colname=ses_colname,
            ses_prefix=ses_prefix,
            with_icv=with_icv,
        )

    else:
        _print_error_and_exit(
            f"Invalid mode: {mode}. Must be one of: {MODE_SINGLE}, {MODE_MULTI}"
        )

    # output directory
    output_dir_path = Path(output_dir_path)
    output_dir_path.mkdir(parents=True, exist_ok=True)

    # get FreeSurfer version number, to prepend to output file names
    fs_version = _get_fs_version(
        input_dir_path, fname_version=FNAME_FS_VERSION, re_version=RE_FS_VERSION
    )
    if fs_version is not None:
        prefix = f"fs{fs_version}-"
    else:
        prefix = ""

    fpath_out = output_dir_path / f"{prefix}subsegmentation_volumes.tsv"
    df.to_csv(fpath_out, sep="\t")
    print(f"Saved aggregated file with shape {df.shape} to {fpath_out}.")


def build_parser() -> argparse.ArgumentParser:
    """Create the parser for the CLI."""
    parser = argparse.ArgumentParser(
        description=(
            "Get FreeSurfer subsegmentation stats combined into a single TSV file."
        )
    )

    # CLI inputs
    parser.add_argument(
        "input_dir_path",
        type=Path,
        help=(
            "Path to the input directory. Can be either a single FreeSurfer subjects "
            f'directories (if "--mode {MODE_SINGLE}" is used) or a directory '
            f'containing multiple FreeSurfer directories (if "--mode {MODE_MULTI}" '
            "is used)."
        ),
    )
    parser.add_argument(
        "output_dir_path",
        type=Path,
        help="Path to the output directory.",
    )
    parser.add_argument(
        "--mode",
        type=str,
        choices=[MODE_SINGLE, MODE_MULTI],
        default=DEFAULT_MODE,
        help=(
            "Whether to process a single FreeSurfer subjects directory or multiple "
            f"directories (default: {DEFAULT_MODE})."
        ),
    )
    parser.add_argument(
        "--with-icv",
        action="store_true",
        default=False,
        help="Whether to extract the SAMSEG ICV measure.",
    )
    parser.add_argument(
        "--sub-colname",
        type=str,
        default=DEFAULT_SUB_COLNAME,
        help=(
            "Column name to use for the subject ID in the final output file "
            f'(default: "{DEFAULT_SUB_COLNAME}").'
        ),
    )
    parser.add_argument(
        "--ses-colname",
        type=str,
        default=DEFAULT_SES_COLNAME,
        help=(
            "Column name to use for the session ID in the final output file "
            f'(default: "{DEFAULT_SES_COLNAME}").'
        ),
    )
    parser.add_argument(
        "--sub-prefix",
        type=str,
        default=DEFAULT_SUB_PREFIX,
        help=(
            "Prefix to strip from the subject IDs in the final output file "
            f'(default: "{DEFAULT_SUB_PREFIX}"). Set as empty string to keep the '
            "original values."
        ),
    )
    parser.add_argument(
        "--ses-prefix",
        type=str,
        default=DEFAULT_SES_PREFIX,
        help=(
            "Prefix to strip from the session IDs in the final output file "
            f'(default: "{DEFAULT_SES_PREFIX}"). Set as empty string to keep the '
            "original values."
        ),
    )
    return parser


if __name__ == "__main__":

    parser = build_parser()
    args = parser.parse_args()
    run(
        input_dir_path=args.input_dir_path,
        output_dir_path=args.output_dir_path,
        mode=args.mode,
        with_icv=args.with_icv,
        sub_colname=args.sub_colname,
        ses_colname=args.ses_colname,
        sub_prefix=args.sub_prefix,
        ses_prefix=args.ses_prefix,
    )

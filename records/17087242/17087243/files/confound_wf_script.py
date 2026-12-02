#!/usr/bin/env python
# coding=utf-8
import argparse
import os
from nb_prep.confound import confound_workflow
from pathlib import Path

if __name__ == "__main__":
    # argparse
    HELPTEXT = """
    Script to extract onavg transform files from fmriprep outputs.
    """
    parser = argparse.ArgumentParser(description=HELPTEXT)
    parser.add_argument(
        "--fp_out",
        type=Path,
        required=True,
        help="Path to the subject's fmriprep output.",
    ),
    parser.add_argument(
        "--nb_dir",
        type=Path,
        required=True,
        help="Path to the parent directory to save the subject's confound output.",
    )
    parser.add_argument(
        '--filter_strings', 
        default=None,
        required=False,
        nargs='+', 
        help='List of files to do, e.g. ses-localizer')
    parser.add_argument(
        '--fd_threshold', 
        default=0.2,
        type=float,
        required=False,
        help='framewise displacement threshold, if not stated the legacy mode will be triggered')
    parser.add_argument(
        '--std_dvars_threshold', 
        default=1.5,
        type=float,
        required=False,
        help='standardized DVARS threshold, if not stated the legacy mode will be triggered')
    parser.add_argument(
        '--min_contiguous', 
        default=3,
        type=int,
        required=False,
        help='minimum volumes of isolated segments to retain')
    
    args = parser.parse_args()
    
    fp_out = args.fp_out
    confounds_dir = os.path.join(args.nb_dir,'confounds')
    fd_threshold = args.fd_threshold
    std_dvars_threshold = args.std_dvars_threshold
    min_contiguous = args.min_contiguous

    if args.filter_strings:
        filter_func = lambda fns: [f for f in fns if any(strings in f for strings in args.filter_strings)]
    else:
        filter_func = None
    os.makedirs(confounds_dir,exist_ok=True)
    confound_workflow(fp_out, confounds_dir, filter_=filter_func,fd_threshold=fd_threshold,std_dvars_threshold=std_dvars_threshold,min_contiguous=min_contiguous)
#!/usr/bin/env python
# coding=utf-8

import argparse
import os
from nb_prep.transform import xform_workflow
from pathlib import Path

# Example usage:
# ROOT="/dartfs/rc/lab/D/DBIC/DBIC/archive/HBN/nipoppy_HBN/derivatives/"
# sid = 'NDARKG697CEW'
# freesurfer_out = os.path.join(ROOT,f"freesurfer/6.0.1/output/sub-{sid}/")
# xform_dir = os.path.join(ROOT,f"nb_prep/0.1.0/output/sub-{sid}/xfms/")
# combinations = [('native', '1step_pial_overlap'), ('onavg-ico32', '1step_pial_overlap')]

if __name__ == "__main__":
    # argparse
    HELPTEXT = """
    Script to extract onavg transform files from Freesurfer outputs.
    """
    parser = argparse.ArgumentParser(description=HELPTEXT)
    parser.add_argument(
        "--freesurfer_out",
        type=Path,
        required=True,
        help="Path to the subject's freesurfer output, e.g. e.g. freesurfer/6.0.1/output/sub-01",
    )
    parser.add_argument(
        "--nb_dir",
        type=Path,
        required=True,
        help="Output parent path, e.g. nb_prep/0.1.0/output/sub-01",
    )
    parser.add_argument(
        '--combinations', 
        nargs='+', 
        required=True, 
        help='List of comma-separated tuples')

    import sys
    
    args = parser.parse_args()
    freesurfer_out = args.freesurfer_out
    sid=os.path.basename(freesurfer_out).split("sub-")[-1]
    xfm_out = os.path.join(args.nb_dir,"xfms")
    combinations = [tuple(item.split(",", 1)) for item in args.combinations]
    
    xform_workflow(
            sid, fs_dir=freesurfer_out, xform_dir=xfm_out,
            combinations=combinations)

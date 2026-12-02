#!/usr/bin/env python
# coding=utf-8

import json
import os
import shutil
from functools import partial
from glob import glob
import argparse
import nibabel as nib
import nitransforms as nt
import numpy as np
from scipy import ndimage as ndi
from scipy import sparse
from nb_prep.volume import mni_affine, mni_coords, find_truncation_boundaries, canonical_volume_coords, aseg_mapping, extract_data_in_mni
from nb_prep.interfaces.surface import (canonical_shift_image,
                                         find_truncation_boundaries,
                                         get_source_fn, prepare_source,
                                         reconstruct_fieldmap_ndarray,
                                         resample_to_canonical_average,
                                         resample_to_surface)
import warnings
                    
def find_file(pattern):
    fns = glob(pattern)
    if len(fns) != 1:
        print(pattern)
        print(fns)
    assert len(fns) == 1
    return fns[0]

def get_volume_coords(self, use_mni=True):
    if use_mni:
        return self.mni_coords
    else:
        return self.canonical_coords

def apply_surface_transform(data, xfm):
    return data @ xfm

def single_run_workflow(
    sid,
    ses_base_folder,
    lr,
    nb_dir,
    fp_out,
    bids_dir,
    xfm_fn=None,
    spaces=["onavg-ico32"],
    n_frames=100,
):
    assert not (fp_out is None)
    if 'hmc_xfm' in xfm_fn:
        base = xfm_fn.split("_from-orig_")[0]
        xfm_fn = None
    else:
        base = xfm_fn.split("_from-boldref_")[0] 
          
    ses = ses_base_folder.split("-")[1]
    with open(base + "_desc-hmc_boldref.json") as f:
        source_fn = json.load(f)["Sources"][0]
    source_fn = source_fn.replace("bids:raw:", bids_dir + "/")

    out_base = os.path.basename(source_fn).rsplit("_bold.nii.gz", 1)[0] 
    post_hoc = {}
    MNItemplate = "MNI152NLin2009cAsym"

    for space in spaces:
        if 'mni' in space:
            tag = '1step_fmriprep_overlap'
            mm = int(space.split('-')[1].replace("mm", ""))
            atlas = nib.load(
                        f'{templateflow_dir}/tpl-{MNItemplate}/tpl-{MNItemplate}_res-{mm:02d}_seg-aseg_dseg.nii.gz')
            atlas = np.asanyarray(atlas.dataobj)
            in_fns = sorted(glob(f'{fp_out}/ses-{ses}/func/{out_base}_space-{MNItemplate}_res-{mm}_desc-preproc_bold.nii.gz'))
            fmri_data = np.asanyarray(nib.load(in_fns[0]).dataobj)
            rois = {}
            for idx, name in aseg_mapping.items():
                if idx not in [3, 42, 8, 47 ,16]: # skip cerebrum, cerebellum and brainstem
                    mask = (atlas == idx)
                    roi = fmri_data[mask,:].T # need transpose to reshape into time x voxels
                    rois[name] = roi
            out_fn = f'{nb_dir}/resampled/{space}/subcortical-freesurfer/{tag}/{out_base}.npy'
            if not os.path.exists(out_fn):
                os.makedirs(os.path.dirname(out_fn), exist_ok=True)
                np.save(out_fn, rois)
        else:
            out_fn = (
                f"{nb_dir}/resampled/{space}/{lr}-cerebrum/1step_pial_overlap/{out_base}.npy"
            )
            if not os.path.exists(out_fn):
                xfm = sparse.load_npz(f"{nb_dir}/xfms/{space}/{sid}_overlap_{lr}h.npz")
                xfm = sparse.diags(np.reciprocal(xfm.sum(axis=1).A.ravel() + 1e-10)) @ xfm
                post_hoc[space] = partial(apply_surface_transform, xfm=xfm)

    LR = lr.upper()

    if xfm_fn is not None:
        fmapid = [_ for _ in xfm_fn.split("_") if _.startswith("to-")][0][3:]

    anat_dir = os.path.expanduser(f"{fp_out}/anat")
    if not os.path.exists(anat_dir):
        anat_dir = glob(f"{fp_out}/ses-*/anat")
        if len(anat_dir) == 0:
            print(sid, fp_out)
            return
        anat_dir = anat_dir[-1]
        
    # For surface files
    surface_files = glob(f"{anat_dir}/sub-{sid}_*hemi-{LR}_pial.surf.gii")
    if not surface_files:
        raise FileNotFoundError(f"No pial surface file found for {sid} {LR}h")
        
    surface_files = glob(f"{anat_dir}/sub-{sid}_*hemi-{LR}_white.surf.gii") 
    if not surface_files:
        raise FileNotFoundError(f"No white surface file found for {sid} {LR}h")

    # For mask files
    mask_files = [_ for _ in glob(f"{anat_dir}/sub-{sid}*_desc-brain_mask.nii.gz") if "_space-" not in _]
    if not mask_files:
        raise FileNotFoundError(f"No brain mask found for {sid}")

    pial, white = (
        nib.load(glob(f"{anat_dir}/sub-{sid}_*" f"hemi-{LR}_{kind}.surf.gii")[0])
        .darrays[0]
        .data.astype(np.float64)
        for kind in ("pial", "white")
    )

    ref_to_t1w = nt.Affine.from_filename(
        base + "_from-boldref_to-T1w_mode-image_desc-coreg_xfm.txt"
    )
    hmc_xfms = nt.LinearTransformsMapping.from_filename(
        base + "_from-orig_to-boldref_mode-image_desc-hmc_xfm.txt"
    )

    source, pe_info = prepare_source(source_fn)

    if xfm_fn is None:
        fmap_coef, fmap_epi = None, None
        ref_to_fmap = None
    else:
        ref_to_fmap = nt.Affine.from_filename(xfm_fn)
        if "ses-" in xfm_fn:
            fmap_coef = [
                nib.load(_)
                for _ in sorted(
                    glob(
                        f"{fp_out}/ses-{ses}/fmap/sub-{sid}_ses-{ses}*_fmapid-{fmapid}_desc-coeff*_fieldmap.nii.gz"
                    )
                )
            ]
            fmap_epi = nib.load(
                find_file(
                    f"{fp_out}/ses-{ses}/fmap/sub-{sid}_ses-{ses}*_fmapid-{fmapid}_desc-preproc_fieldmap.nii.gz"
                )
            )
        else:
            fmap_coef = [
                nib.load(_)
                for _ in sorted(
                    glob(
                        f"{fp_out}/fmap/sub-{sid}*_fmapid-{fmapid}_desc-coeff*_fieldmap.nii.gz"
                    )
                )
            ]
            fmap_epi = nib.load(
                find_file(
                    f"{fp_out}/fmap/sub-{sid}*_fmapid-{fmapid}_desc-preproc_fieldmap.nii.gz"
                )
            )

    if len(post_hoc):
        resampled = resample_to_surface(
            pial,
            white,
            5,
            source,
            hmc_xfms,
            ref_to_t1w,
            ref_to_fmap,
            fmap_coef,
            fmap_epi,
            pe_info,
            post_hoc=post_hoc,
        )
        for space in post_hoc:
            out_fn = f"{nb_dir}/resampled/{space}/{lr}-cerebrum/1step_pial_overlap/{out_base}.npy"
            os.makedirs(os.path.dirname(out_fn), exist_ok=True)
            data = resampled[space]
            np.save(out_fn, data)

if __name__ == "__main__": 
    parser = argparse.ArgumentParser(description='Run resampling for a specific subject.')
    parser.add_argument('--bids_dir', default="../bids",
                       help='Path to BIDS directory')
    parser.add_argument('--nb_dir',default="nb_prep/0.1.0/output/sub-01",
                        help='Path to nb_prep output directory')
    parser.add_argument('--fp_out',default="fmriprep/25.0.0/output/sub-01",
                        help='Path to fmriprep output directory')
    parser.add_argument('--templateflow_dir',default="$HOME/.cache/templateflow",
                        help='Path to templateflow directory')
    parser.add_argument('--filter_strings', default=None,
                        required=False, nargs='+', help='List of files to do, e.g. task-movieDM')
    parser.add_argument('--cortical_space', default='onavg-ico32',
                        required=False,nargs='+', help='Cortical surface to resample to')
    parser.add_argument('--subcortical_space', default='mni-2mm',
                        required=False,nargs='+', help='Subcortical space output, need it to find the atlas with the right resolution')
    args = parser.parse_args()
    bids_dir = args.bids_dir
    nb_dir = args.nb_dir
    fp_out = args.fp_out
    cortical_space = args.cortical_space
    subcortical_space = args.subcortical_space
    templateflow_dir = args.templateflow_dir

    sid=os.path.basename(fp_out).split("sub-")[-1]
    ses_folders = sorted(glob(f"{fp_out}/ses-*"))
    print(ses_folders)
    for session_folder in ses_folders:
        ses_base_folder = os.path.basename(session_folder)
        xfm_fns = sorted(
            glob(f"{session_folder}/func/sub-*_from-boldref_to-auto*_mode-image_xfm.txt") # This looks for all runs
        )
        if not xfm_fns: 
            warnings.warn('No fieldmap workflow found in fmriprep output')
            xfm_fns = sorted(
                glob(f"{session_folder}/func/sub-*_from-orig_to-*hmc_xfm.txt") # This looks for all runs
            )
            if not xfm_fns:
                raise ValueError("No transforms found in fmriprep output")
        if args.filter_strings:
            xfm_fns = [f for f in xfm_fns if any(strings in f for strings in args.filter_strings)]
        print(xfm_fns)
        for xfm_fn in xfm_fns:
            try:
                # Cortical 
                for lr in "lr":
                    single_run_workflow(
                        sid, ses_base_folder, lr, nb_dir, fp_out, bids_dir, xfm_fn=xfm_fn,spaces=cortical_space,
                    )
            except Exception as e:
                print(f"Error processing cortical for {xfm_fn}: {e}")
                pass
            try:
                # Subcortical
                single_run_workflow(
                        sid, ses_base_folder, lr, nb_dir, fp_out, bids_dir, xfm_fn=xfm_fn,spaces=subcortical_space,
                    )
            except Exception as e:
                print(f"Error processing subcortical for {xfm_fn}: {e}")
                continue
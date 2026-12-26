"""Geometry and absolute sensitivity checks independent of the optional solver."""

import numpy as np
import pytest
from scipy.sparse import coo_matrix

from fnirs_flow.adapters.cedalion_contracts import _check_sensitivity_column
from fnirs_flow.adapters.cedalion_steps import _check_mask_grids, _mcx_voxel_volume


@pytest.mark.parametrize("side", [0.5, 1.0, 3.0])
def test_constant_fluence_has_linear_volume_scaling(side):
    affine = np.array([[0, -side, 0, 22], [side, 0, 0, 34], [0, 0, -side, 17], [0, 0, 0, 1]])
    volume = _mcx_voxel_volume(affine)
    assert volume == pytest.approx(side**3)
    # Three voxels with two brain vertices and one scalp vertex. A
    # homogeneous field gives (2 * 3) / 4 per unit volume at each voxel.
    source, detector = np.full((3, 1, 1), 2.0), np.full((3, 1, 1), 3.0)
    mappings = [coo_matrix([[1, 0], [0.25, 0.75], [0, 0]]), coo_matrix([[0], [0], [1]])]
    expected = np.array([1.875, 1.125, 1.50]) * side**3
    _check_sensitivity_column(expected, source, detector, mappings, 4.0, volume)
    for wrong in (expected * 2, expected[::-1], np.full(3, np.nan)):
        with pytest.raises(ValueError, match="normalization"):
            _check_sensitivity_column(wrong, source, detector, mappings, 4.0, volume)
    with pytest.raises(ValueError, match="fluence"):
        _check_sensitivity_column(expected, source, detector, mappings, 0.0, volume)


@pytest.mark.parametrize("diagonal", [[1, 2, 1, 1], [0, 0, 0, 1], [np.nan, 1, 1, 1]])
def test_invalid_mcx_voxel_grid(diagonal):
    with pytest.raises(ValueError):
        _mcx_voxel_volume(np.diag(diagonal))


def test_equal_volume_does_not_make_a_sheared_grid_cubic():
    affine = np.eye(4)
    affine[0, 2] = 0.2
    with pytest.raises(ValueError, match="cubic"):
        _mcx_voxel_volume(affine)


def test_invalid_or_unmapped_fluence_grids_cannot_validate_normalization():
    field = np.ones((2, 1, 1))
    vertices = [coo_matrix([[1], [1]])]
    with pytest.raises(ValueError, match="Fluence grids"):
        _check_sensitivity_column(np.array([2.]), field, field[:1], vertices, 1., 1.)
    with pytest.raises(ValueError, match="vertex map"):
        _check_sensitivity_column(np.array([2.]), field, field, [coo_matrix([[1]])], 1., 1.)
    with pytest.raises(ValueError, match="Invalid voxel integral"):
        _check_sensitivity_column(np.array([0.]), field, field * 0, vertices, 1., 1.)


def test_segmentation_masks_must_share_a_physical_grid(tmp_path):
    nib = pytest.importorskip("nibabel")
    data = np.zeros((3, 3, 3), dtype=np.uint8)
    masks = {"gm": "one.nii", "wm": "two.nii"}
    for name in masks.values():
        nib.save(nib.Nifti1Image(data, np.eye(4)), tmp_path / name)
    _check_mask_grids(str(tmp_path), masks)
    shifted = np.eye(4)
    shifted[0, 3] = 2
    nib.save(nib.Nifti1Image(data, shifted), tmp_path / "two.nii")
    with pytest.raises(ValueError, match="physical grid"):
        _check_mask_grids(str(tmp_path), masks)

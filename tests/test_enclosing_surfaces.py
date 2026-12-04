#
# --------------------------------------------------------------------------------
# SPDX-FileCopyrightText: 2026 Martin Jan Köhler and Harald Pretl
# Johannes Kepler University, Institute for Integrated Circuits.
#
# This file is part of kpex-plugin-palace
# (see https://github.com/iic-jku/kpex-plugin-palace).
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.
# SPDX-License-Identifier: GPL-3.0-or-later
# --------------------------------------------------------------------------------
#

"""Enclosing charge surfaces must preserve geometry, identities and raw evidence."""

from dataclasses import replace
from pathlib import Path

import pytest

from kpex.plugin_api.v1.calibration import CalibrationError
from klayout_pex_plugins.palace.options import EnclosingSurfaceOptions, PalaceSolveOptions
from klayout_pex_plugins.palace.surfaces import partition_requests, expanded_bounds
from klayout_pex_plugins.palace.results import read_matrix, PalaceResultError
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import ElectrostaticBoundaryConditions as Boundary


def test_clearance_is_physical_and_independent_of_mesh_scale():
    bounds = {'A': ((0, 0, 1), (6, 8, 1.4)), 'B': ((0, 0, 2), (6, 8, 2.4))}
    options = PalaceSolveOptions(enclosing_surfaces=(EnclosingSurfaceOptions('A', .5, .5, .1),))
    request = partition_requests(bounds, options.enclosing_surfaces)[0]
    assert request.lower_um == (-.5, -.5, .5)
    assert request.upper_um == (6.5, 8.5, 1.5)
    assert partition_requests(bounds, replace(options, mesh_scale=.25).enclosing_surfaces)[0] == request


@pytest.mark.parametrize('above,valid', [(0.599999, True), (.6, False), (.600001, False)])
def test_surface_must_not_touch_or_enclose_another_conductor(above: float, valid: bool):
    # Immediately below / on / beyond B's bottom. Touching is ambiguous to the mesher.
    bounds = {'A': ((0, 0, 1), (6, 8, 1.4)), 'B': ((0, 0, 2), (6, 8, 2.4))}
    request = EnclosingSurfaceOptions('A', .1, .1, above)
    if valid:
        assert partition_requests(bounds, (request,))
    else:
        with pytest.raises(CalibrationError, match='contains or touches'):
            partition_requests(bounds, (request,))


def test_unknown_or_unsupported_geometry_has_no_silent_fallback():
    with pytest.raises(CalibrationError, match='rectangular'):
        partition_requests({}, (EnclosingSurfaceOptions('A', .1, .1, .1),))
    with pytest.raises(CalibrationError, match='Unknown.*valid values: B'):
        partition_requests({'B': ((0, 0, 1), (1, 1, 2))}, (EnclosingSurfaceOptions('A', .1, .1, .1),))
    with pytest.raises(CalibrationError, match='strictly expanded'):
        expanded_bounds(((1e20, 1e20, 1e20), (2e20, 2e20, 2e20)), EnclosingSurfaceOptions('A', 1e-20, 1e-20, 1e-20))


def test_extra_direct_flux_does_not_replace_selected_charge(tmp_path: Path):
    flux = tmp_path / 'surface-F.csv'
    voltage = tmp_path / 'terminal-V.csv'
    # Selected IDs differ from terminal IDs; columns and excitations are permuted.
    flux.write_text('i, Φ_elec[30] (C), Φ_elec[5] (C), Φ_elec[20] (C), Φ_elec[9] (C), Φ_elec[2] (C)\n'
                    '5,12e-15,80e-15,-4e-15,-8e-15,-40e-15\n'
                    '9,-6e-15,-60e-15,-3e-15,9e-15,-30e-15\n'
                    '2,-8e-15,-80e-15,10e-15,-2e-15,100e-15\n', encoding='utf-8')
    voltage.write_text('i, V_inc[i] (V)\n2,2\n9,3\n5,4\n', encoding='utf-8')
    args = (flux, {2: 'A', 5: 'B', 9: 'subs'}, ['A', 'B'], 'subs', Boundary.ZERO_NORMAL_FLUX)
    native, _ = read_matrix(*args, excitation_path=voltage,
                           flux_indices={2: 20, 5: 30, 9: 9}, declared_flux_indices={2, 5, 9, 20, 30})
    assert native.rows[0].values[:] == pytest.approx([5e-15, -1e-15, -1e-15], rel=1e-14, abs=0)
    assert native.rows[1].values[:] == pytest.approx([-4e-15, 3e-15, -2e-15], rel=1e-14, abs=0)
    # Even unselected direct diagnostics are evidence: missing/nonfinite data fails.
    flux.write_text(flux.read_text(encoding='utf-8').replace('80e-15', 'nan'), encoding='utf-8')
    with pytest.raises(PalaceResultError, match='Nonfinite'):
        read_matrix(*args, excitation_path=voltage,
                    flux_indices={2: 20, 5: 30, 9: 9}, declared_flux_indices={2, 5, 9, 20, 30})


def test_enclosing_boxes_must_not_overlap_each_other():
    bounds = {'A': ((0, 0, 1), (6, 8, 1.4)), 'B': ((0, 0, 2), (6, 8, 2.4))}
    with pytest.raises(CalibrationError, match='overlap or touch'):
        partition_requests(bounds, (EnclosingSurfaceOptions('A', .1, .1, .35),
                                    EnclosingSurfaceOptions('B', .1, .3, .1)))

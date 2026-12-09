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

"""Two small serial solves cover preparation through verified collection."""

from pathlib import Path
import shutil

import pytest

from kpex.plugin_api.v1.calibration_artifacts import artifact_reference, read_message
from kpex_protobuf.kpex.calibration.solving_pb2 import CalibrationRunCase
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import ElectrostaticBoundaryConditions as Boundary
from klayout_pex_plugins.palace.calibration import PalaceCalibrationBackend
from klayout_pex_plugins.palace.execution import prepare_case
from klayout_pex_plugins.palace.options import PalaceSolveOptions, EnclosingSurfaceOptions
from klayout_pex_plugins.palace.protobuf.calibration_pb2 import CalibrationInput
from .conftest import load_scene
from .native_simulation import solve_and_collect


@pytest.mark.slow
@pytest.mark.skipif(shutil.which('palace') is None, reason='Palace executable is not installed')
def test_grounded_exterior_sweep_preserves_stack_and_collects_charge(tmp_path: Path):
    scene = load_scene('enclosing_plates.pex25d')
    original = scene.SerializeToString(deterministic=True)
    backend = PalaceCalibrationBackend()
    solver = backend.solver_identity('palace')
    receipts, self_capacitances = [], []
    # Two small serial solves exercise native execution and independent flux
    # collection. Extensive parameter/validation cases stay in the unit tests.
    for padding in (.5, 1.0):
        root = tmp_path / str(padding)
        directory = root / 'cases/example/inputs'
        directory.mkdir(parents=True)
        case = CalibrationRunCase(case_id='example', log_path='cases/example/solver.log')
        options = PalaceSolveOptions(mesh_size_edge_um=.1, mesh_size_max_um=.6, polynomial_order=3,
            linear_solver_tolerance=1e-10, outer_boundary=Boundary.GROUND, exterior_padding_um=padding,
            enclosing_surfaces=(EnclosingSurfaceOptions('A', .15, .2, .1),
                                EnclosingSurfaceOptions('B', .15, .1, .2),
                                EnclosingSurfaceOptions('subs', .1, .1, .1)))
        paths, primary = prepare_case(scene, directory, options, case)
        case.primary_input_path = primary.relative_to(root).as_posix()
        case.inputs.extend(artifact_reference(path, root) for path in paths)
        record = solve_and_collect(root, case, options, backend, solver)
        receipt = read_message(primary.with_name('calibration-input.pb.json'), CalibrationInput())
        receipts.append(receipt)
        energy, charge = (item.native_matrix for item in record.evaluations)
        assert list(energy.conductor_ids) == ['subs', 'A', 'B']
        for i in range(3):
            for j in range(3):
                value = energy.rows[i].values[j]
                # Same 2 aF / 2% numerical cross-check as the existing surface tests.
                assert abs(charge.rows[i].values[j] - value) <= max(2e-18, .02 * abs(value))
        self_capacitances.append(energy.rows[0].values[0])
        assert scene.SerializeToString(deterministic=True) == original
    assert receipts[0].domain.physical_stack_extent == receipts[1].domain.physical_stack_extent
    assert receipts[0].terminals == receipts[1].terminals
    assert receipts[0].domain.numerical_extent != receipts[1].domain.numerical_extent
    # A closer grounded enclosure adds capacitance. This checks the actual field
    # problem changed, not merely its metadata or meshing statistics.
    assert 0 < self_capacitances[1] < self_capacitances[0]

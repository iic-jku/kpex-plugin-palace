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

"""One small real mesh and solve covers preparation through verified collection."""

from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
from typing import Tuple

import pytest

from kpex.plugin_api.v1.calibration_artifacts import artifact_reference, read_message, write_message
from kpex_protobuf.kpex.calibration.preparation_pb2 import CalibrationCase
from kpex_protobuf.kpex.calibration.solving_pb2 import CalibrationCaseResult, CalibrationRunCase, CalibrationRunCheckpoint
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import CapacitanceDerivation as Derivation
from kpex_protobuf.kpex.result.solver_execution_pb2 import SolverIdentity
from klayout_pex_plugins.palace.calibration import PalaceCalibrationBackend
from klayout_pex_plugins.palace.execution import prepare_case
from klayout_pex_plugins.palace.options import EnclosingSurfaceOptions, PalaceSolveOptions
from klayout_pex_plugins.palace.protobuf.calibration_pb2 import CalibrationInput
from klayout_pex_plugins.palace.results import read_matrix
from .conftest import load_scene


@pytest.fixture(scope='module')
def prepared_surfaces(tmp_path_factory: pytest.TempPathFactory) -> Tuple[Path, CalibrationRunCase, PalaceSolveOptions]:
    root = tmp_path_factory.mktemp('enclosing-surfaces')
    directory = root / 'cases/example/inputs'
    directory.mkdir(parents=True)
    case = CalibrationRunCase(case_id='example', log_path='cases/example/solver.log')
    options = PalaceSolveOptions(mesh_size_edge_um=.1, mesh_size_max_um=.6, polynomial_order=3,
        error_estimator_tolerance=1e-6,
        enclosing_surfaces=(EnclosingSurfaceOptions('A', .15, .2, .1),
                            EnclosingSurfaceOptions('B', .15, .1, .2)))
    paths, primary = prepare_case(load_scene('enclosing_plates.pex25d'), directory, options, case)
    case.primary_input_path = primary.relative_to(root).as_posix()
    case.inputs.extend(artifact_reference(path, root) for path in paths)
    return root, case, options


def test_preparation_records_selected_and_direct_surfaces(prepared_surfaces: Tuple[Path, CalibrationRunCase, PalaceSolveOptions]):
    root, case, options = prepared_surfaces
    receipt = read_message(root / 'cases/example/inputs/calibration-input.pb.json', CalibrationInput())
    assert [(t.index, t.conductor_id) for t in receipt.terminals] == [(1, 'subs'), (2, 'A'), (3, 'B')]
    assert [(s.index, s.boundary_attribute) for s in receipt.flux_surfaces] == [(1, 1), (2, 5), (3, 6)]
    assert [(s.index, s.boundary_attribute) for s in receipt.direct_flux_surfaces] == [(1, 1), (7, 2), (8, 3)]
    assert receipt.flux_surfaces[1].lower_bound.z == .3
    assert receipt.flux_surfaces[1].upper_bound.z == pytest.approx(.8, rel=1e-14, abs=0)
    config = json.loads((root / case.primary_input_path).read_text(encoding='utf-8'))
    assert config['Solver']['Linear']['EstimatorTol'] == 1e-6
    assert receipt.controls.error_estimator_tolerance == 1e-6
    assert config['Model']['Refinement']['MaxIts'] == 0
    assert config['Boundaries']['ZeroCharge']['Attributes'] == [4]
    assert len(config['Boundaries']['Postprocessing']['SurfaceFlux']) == 5


def _solve_and_collect(root: Path, case: CalibrationRunCase, options: PalaceSolveOptions,
                       backend: PalaceCalibrationBackend, solver: SolverIdentity) -> CalibrationCaseResult:
    primary = root / case.primary_input_path
    log = root / case.log_path
    with log.open('w', encoding='utf-8') as stream:
        result = subprocess.run(backend.execution_arguments(case, solver, root, options),
                                cwd=primary.parent, stdout=stream, stderr=subprocess.STDOUT, timeout=180)
    assert result.returncode == 0, log.read_text(encoding='utf-8')
    checkpoint = CalibrationRunCheckpoint(case_id=case.case_id, log=artifact_reference(log, root))
    for output in case.outputs:
        path = root / output.path
        if path.is_file():
            checkpoint.outputs.add(artifact=artifact_reference(path, root), role=output.role)
    pattern = CalibrationCase(id=case.case_id)
    pattern.measurement.conductor_order.extend(['A', 'B'])
    pattern.measurement.reference.profile = 'subs'
    record = CalibrationCaseResult(case_id=case.case_id)
    backend.collect_result(case, checkpoint, pattern, root, solver.version, record)
    assert record.status == CalibrationCaseResult.COLLECTED, record.diagnostics
    backend.verify_result(case, checkpoint, pattern, root, record, solver.version)
    return record


@pytest.mark.slow
@pytest.mark.skipif(shutil.which('palace') is None, reason='Palace executable is not installed')
def test_solve_collect_and_verify_enclosing_surface_charge(
        prepared_surfaces: Tuple[Path, CalibrationRunCase, PalaceSolveOptions], tmp_path: Path):
    root, case, options = prepared_surfaces
    backend = PalaceCalibrationBackend()
    solver = backend.solver_identity('palace')
    primary = root / case.primary_input_path
    record = _solve_and_collect(root, case, options, backend, solver)
    assert [item.derivation for item in record.evaluations] == [Derivation.FIELD_ENERGY, Derivation.SURFACE_CHARGE]
    energy, charge = (item.measured_matrix for item in record.evaluations)
    for row, column in ((0, 1), (1, 0)):
        expected = energy.rows[row].values[column]
        assert expected < 0
        assert abs(charge.rows[row].values[column] - expected) <= max(2e-18, .02 * abs(expected))
    # The diagnostic matrix is still independently readable from the same raw CSV.
    receipt = read_message(primary.with_name('calibration-input.pb.json'), CalibrationInput())
    direct, _ = read_matrix(primary.parent.parent / 'postpro/surface-F.csv',
        {t.index: t.conductor_id for t in receipt.terminals}, ['A', 'B'], 'subs', receipt.outer_boundary,
        excitation_path=primary.parent.parent / 'postpro/terminal-V.csv',
        flux_indices={s.terminal_index: s.index for s in receipt.direct_flux_surfaces},
        declared_flux_indices={s.index for s in (*receipt.flux_surfaces, *receipt.direct_flux_surfaces)})
    assert direct.conductor_ids[:] == ['subs', 'A', 'B']
    assert direct.rows[1].values[2] < 0

    # Compare identical geometry and mesh with the faster fixed-mesh estimator setting.
    # Estimation happens after the field solution; physical CSVs must remain exact.
    relaxed_root = tmp_path / 'relaxed-estimator'
    relaxed_primary = relaxed_root / case.primary_input_path
    shutil.copytree(primary.parent, relaxed_primary.parent)
    relaxed_options = replace(options, error_estimator_tolerance=1e-2)
    relaxed_config = json.loads(relaxed_primary.read_text(encoding='utf-8'))
    relaxed_config['Solver']['Linear']['EstimatorTol'] = 1e-2
    relaxed_primary.write_text(json.dumps(relaxed_config), encoding='utf-8')
    receipt_path = relaxed_primary.with_name('calibration-input.pb.json')
    relaxed_receipt = read_message(receipt_path, CalibrationInput())
    relaxed_receipt.controls.error_estimator_tolerance = 1e-2
    write_message(receipt_path, relaxed_receipt, replace=True)
    relaxed_case = CalibrationRunCase()
    relaxed_case.CopyFrom(case)
    del relaxed_case.inputs[:]
    relaxed_case.inputs.extend(artifact_reference(relaxed_root / item.path, relaxed_root) for item in case.inputs)
    relaxed_record = _solve_and_collect(relaxed_root, relaxed_case, relaxed_options, backend, solver)
    for actual, expected in zip(relaxed_record.evaluations, record.evaluations):
        assert actual.native_matrix == expected.native_matrix
        assert actual.measured_matrix == expected.measured_matrix
    for name in ('terminal-C.csv', 'terminal-Cm.csv', 'terminal-V.csv', 'surface-F.csv'):
        assert (relaxed_primary.parent.parent / 'postpro' / name).read_bytes() == (
            primary.parent.parent / 'postpro' / name).read_bytes(), name

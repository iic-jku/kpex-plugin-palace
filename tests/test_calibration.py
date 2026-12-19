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

"""Backend evidence tests cover malformed, incomplete and altered saved results."""

from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
from typing import Tuple

import pytest
from google.protobuf.json_format import MessageToJson

from kpex.plugin_api.v1.artifacts import ArtifactError, artifact_reference, read_message, write_message
from kpex.calibration.validation import CalibrationError
from kpex.plugin_api.v1.field_solver import FieldSolverError
from kpex.calibration.backend import calibration_backend
from kpex_protobuf.kpex.calibration.preparation_pb2 import CalibrationCase
from kpex_protobuf.kpex.calibration.solving_pb2 import CalibrationRunManifest
from kpex_protobuf.kpex.result.solver_run_pb2 import SolverRunCase, SolverRunCaseResult, SolverRunCheckpoint
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import CapacitanceDerivation as Derivation, ElectrostaticBoundaryConditions as Boundary
from kpex_protobuf.kpex.result.solver_execution_pb2 import SolverArtifactRole as Role, SolverIdentity
from klayout_pex_plugins.palace.options import EnclosingSurfaceOptions, PalaceSolveOptions, options_message, options_from_message
from klayout_pex_plugins.palace.field_solver import PalaceBackend
from klayout_pex_plugins.palace.protobuf.calibration_pb2 import CalibrationInput
from .native_reports import reports
from klayout_pex_plugins.palace.options import controls_message


@pytest.fixture
def evidence(tmp_path: Path):
    root = tmp_path
    directory = root / 'cases/example/inputs'
    directory.mkdir(parents=True)
    postpro = directory.parent / 'postpro'
    postpro.mkdir()
    paths = list(reports(postpro))
    primary = directory / 'config.json'
    primary.write_text(json.dumps({
        'Problem': {'Type': 'Electrostatic'}, 'Model': {'Mesh': 'mesh.msh', 'L0': 1e-6},
        'Solver': {'Order': 1, 'Linear': {'Type': 'BoomerAMG', 'KSPType': 'CG', 'Tol': 1e-8, 'MaxIts': 200,
                                         'EstimatorTol': 1e-2}},
        'Boundaries': {'Terminal': [{'Index': tag, 'Attributes': [tag]} for tag in (2, 5, 9)],
                       'ZeroCharge': {'Attributes': [10]},
                       'Postprocessing': {'SurfaceFlux': [{'Index': tag, 'Attributes': [tag],
                           'Type': 'Electric', 'Center': [0, 0, tag]} for tag in (2, 5, 9)]}}}), encoding='utf-8')
    metadata = CalibrationInput(outer_boundary=Boundary.ZERO_NORMAL_FLUX, surface_charge=True,
                                controls=controls_message(options_message(PalaceSolveOptions()).solver_controls))
    from kpex.plugin_api.v1.electrostatic_domain import domain_geometry
    from kpex_protobuf.kpex.pex25d.pex25d_units_pb2 import Units
    metadata.domain.CopyFrom(domain_geometry(
        Units(length=Units.LENGTH_UNIT_UM, grid_numerator=1, grid_denominator=1000),
        (-1000, -1000, 0), (1000, 1000, 10000), 0, 1))
    for tag, name in ((2, 'A'), (5, 'B'), (9, 'subs')):
        terminal = metadata.terminals.add(index=tag, conductor_id=name)
        terminal.lower_bound.CopyFrom(CalibrationInput.PointUm(x=-.5, y=-.5, z=tag-.5))
        terminal.upper_bound.CopyFrom(CalibrationInput.PointUm(x=.5, y=.5, z=tag+.5))
        metadata.flux_surfaces.add(index=tag, terminal_index=tag, boundary_attribute=tag,
                                  orientation_center=CalibrationInput.PointUm(z=tag))
    metadata.mesh_statistics.mesh_nodes = 4
    metadata.mesh_statistics.mesh_tetrahedra = 1
    saved = write_message(directory / 'calibration-input.pb.json', metadata)
    native = postpro / 'palace.json'
    native.write_text(json.dumps({'GitTag': 'v-test', 'Problem': {'MeshElements': 1, 'DegreesOfFreedom': 2},
                                 'LinearSolver': {'TotalSolves': 3}}), encoding='utf-8')
    paths.append(native)
    log = directory.parent / 'solver.log'
    log.write_text('PCG solver converged in 2 iterations\n' * 3, encoding='utf-8')
    case = SolverRunCase(case_id='example', primary_input_path=primary.relative_to(root).as_posix(),
                              log_path=log.relative_to(root).as_posix())
    case.inputs.extend(artifact_reference(path, root) for path in (primary, saved))
    checkpoint = SolverRunCheckpoint(case_id='example', log=artifact_reference(log, root))
    for path in paths:
        ref = artifact_reference(path, root)
        case.outputs.add(path=ref.path, role=Role.NUMERICAL_REPORT, required=True)
        checkpoint.outputs.add(artifact=ref, role=Role.NUMERICAL_REPORT)
    pattern = CalibrationCase(id='example')
    pattern.measurement.conductor_order.extend(['A', 'B'])
    pattern.measurement.reference.profile = 'subs'
    return root, case, checkpoint, pattern


CONDUCTORS = ('A', 'B', 'subs')


def collect(evidence, conductor_ids: Tuple[str, ...] = CONDUCTORS,
            options: PalaceSolveOptions = PalaceSolveOptions()) -> SolverRunCaseResult:
    root, case, checkpoint, pattern = evidence
    record = SolverRunCaseResult(case_id='example')
    PalaceBackend().collect_result(case, checkpoint, root, SolverIdentity(name='palace', version='v-test'),
                                   options, conductor_ids, record)
    return record


ENCLOSING_A = EnclosingSurfaceOptions('A', .1, .1, .1)


def test_collect_native_energy_and_directed_charge(evidence):
    result = collect(evidence)
    assert result.status == SolverRunCaseResult.COLLECTED, result.diagnostics
    assert result.primary_derivation == Derivation.FIELD_ENERGY
    assert [item.derivation for item in result.evaluations] == [Derivation.FIELD_ENERGY, Derivation.SURFACE_CHARGE]
    assert result.evaluations[1].native_matrix.rows[0].values[2] == pytest.approx(-1.2e-15, rel=1e-14, abs=0)
    # The consumer selects grounded conductors from the matrices of all conductors.
    assert all(list(item.native_matrix.conductor_ids) == list(CONDUCTORS) for item in result.evaluations)
    assert not any(item.HasField('measured_matrix') for item in result.evaluations)
    assert collect(evidence) == result


# Collection without qualification must not attribute a matrix to other numerical controls
# than those of its preparation. The polynomial order is part of the deck, the mesh scale only
# of the receipt. Scheduling options are no numerical controls and may differ between runs.
@pytest.mark.parametrize('options, collected', [
    (PalaceSolveOptions(), True),
    (PalaceSolveOptions(threads_per_job=2, solver_timeout_seconds=7), True),
    (PalaceSolveOptions(polynomial_order=2), False),
    (PalaceSolveOptions(mesh_scale=.5), False),
])
def test_collection_requires_the_prepared_numerical_controls(evidence, options: PalaceSolveOptions,
                                                            collected: bool):
    result = collect(evidence, options=options)
    if collected:
        assert result.status == SolverRunCaseResult.COLLECTED, result.diagnostics
    else:
        assert result.status == SolverRunCaseResult.INVALID_RESULT
        assert 'other numerical controls than requested' in result.diagnostics[0]
        assert not result.evaluations


# A missing, unknown or repeated identity would mislabel or drop a matrix axis.
@pytest.mark.parametrize('conductor_ids', [('A', 'B'), (*CONDUCTORS, 'C'), ('A', 'B', 'B', 'subs')])
def test_collection_requires_exactly_the_requested_conductors(evidence, conductor_ids: Tuple[str, ...]):
    result = collect(evidence, conductor_ids)
    assert result.status == SolverRunCaseResult.INVALID_RESULT
    assert 'exactly the conductors of the case' in result.diagnostics[0]
    assert not result.evaluations


@pytest.mark.parametrize('defect', ['nonconverged', 'missing-solve', 'missing-voltage', 'version', 'mesh', 'count-type', 'mapping'])
def test_incomplete_or_inconsistent_evidence_is_invalid(evidence, defect: str):
    root, case, checkpoint, pattern = evidence
    if defect in ('nonconverged', 'missing-solve'):
        (root / case.log_path).write_text('PCG solver did NOT converge in 200 iterations\n' if defect == 'nonconverged'
                                        else 'PCG solver converged in 2 iterations\n', encoding='utf-8')
    elif defect == 'missing-voltage':
        del checkpoint.outputs[2]
    elif defect == 'mapping':
        path = root / 'cases/example/inputs/calibration-input.pb.json'
        data = read_message(path, CalibrationInput())
        data.terminals[0].index = data.terminals[1].index
        write_message(path, data, replace=True)
    else:
        path = root / 'cases/example/postpro/palace.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        if defect == 'version': data['GitTag'] = 'another-build'
        elif defect == 'mesh': data['Problem']['MeshElements'] = 2
        else: data['LinearSolver']['TotalSolves'] = True
        path.write_text(json.dumps(data), encoding='utf-8')
    result = collect(evidence)
    assert result.status == SolverRunCaseResult.INVALID_RESULT
    assert result.diagnostics
    assert not result.evaluations


@pytest.mark.parametrize('name,value', [
    ('mesh_scale', 0), ('mesh_scale', -1), ('mesh_scale', float('nan')),
    ('mesh_scale', float('inf')), ('mesh_scale', 10**400), ('mesh_scale', True), ('mesh_scale', 1e308),
    ('linear_solver_tolerance', 0), ('linear_solver_tolerance', 1), ('linear_solver_tolerance', 1.01),
    ('polynomial_order', 0), ('polynomial_order', 1.5), ('polynomial_order', True),
    ('linear_solver_max_iterations', 0), ('mesh_size_max_um', 0.5), ('outer_boundary', Boundary.OPEN_DOMAIN), ('outer_boundary', float(Boundary.GROUND)),
])
def test_invalid_options_rejected_before_meshing(name: str, value):
    with pytest.raises(FieldSolverError):
        replace(PalaceSolveOptions(), **{name: value})


def test_options_roundtrip_and_registered_backend():
    options = PalaceSolveOptions(polynomial_order=2, outer_boundary=Boundary.GROUND, mesh_scale=0.5)
    assert options_from_message(options_message(options)) == options
    assert calibration_backend('palace').solver_name() == 'palace'


def test_cold_saved_options_load_without_mesher(tmp_path: Path):
    path = tmp_path / 'manifest.pb.json'
    write_message(path, CalibrationRunManifest(options=options_message(PalaceSolveOptions(
        enclosing_surfaces=(EnclosingSurfaceOptions('A', .1, .1, .1),)))))
    code = """
import sys
from pathlib import Path
from kpex.plugin_api.v1.artifacts import read_message
from kpex_protobuf.kpex.calibration.solving_pb2 import CalibrationRunManifest
value = read_message(Path(sys.argv[1]), CalibrationRunManifest())
assert value.options.solver_controls.TypeName() == 'kpex.palace.CalibrationControls'
assert not any(name.startswith(('klayout.', 'gmsh', 'klayout_pex_plugins.gmsh')) for name in sys.modules)
"""
    result = subprocess.run([sys.executable, '-c', code, str(path)], capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


def test_unknown_plugin_controls_field_is_not_ignored(tmp_path: Path):
    message = CalibrationRunManifest(options=options_message(PalaceSolveOptions()))
    data = json.loads(MessageToJson(message))
    data['options']['solverControls']['inventedControl'] = 1
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(ArtifactError, match='inventedControl'):
        read_message(path, CalibrationRunManifest())


@pytest.mark.parametrize('defect', ['tolerance', 'order', 'boundary', 'terminal', 'flux', 'center'])
def test_native_input_must_match_typed_preparation(evidence, defect: str):
    root, case, checkpoint, pattern = evidence
    path = root / case.primary_input_path
    data = json.loads(path.read_text(encoding='utf-8'))
    if defect == 'tolerance':
        data['Solver']['Linear']['Tol'] = 1e-3
    elif defect == 'order':
        data['Solver']['Order'] = 2
    elif defect == 'boundary':
        data['Boundaries']['Ground'] = data['Boundaries'].pop('ZeroCharge')
    elif defect == 'terminal':
        data['Boundaries']['Terminal'][0]['Attributes'] = [5]
    elif defect == 'flux':
        del data['Boundaries']['Postprocessing']
    else:
        data['Boundaries']['Postprocessing']['SurfaceFlux'][0]['Center'][0] = float('nan')
    path.write_text(json.dumps(data), encoding='utf-8')
    record = collect(evidence)
    assert record.status == SolverRunCaseResult.INVALID_RESULT
    assert not record.evaluations


def test_refinement_uses_physical_size_and_rejects_changed_receipt(evidence):
    from types import SimpleNamespace
    from kpex_protobuf.kpex.calibration.qualification_pb2 import CalibrationRefinementAxis as Axis
    from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene
    root, case, checkpoint, pattern = evidence
    manifest = CalibrationRunManifest(options=options_message(PalaceSolveOptions()), cases=[case])
    run = SimpleNamespace(manifest=manifest, root=root, collection=SimpleNamespace(
        run_manifest=SimpleNamespace(path='manifest.json')), preparation=SimpleNamespace(domain_margin_grid=20))
    measurement = SimpleNamespace(run=run, pattern=pattern, scene=PEX25DScene(), solver_inputs=(
        ('cases/example/inputs/mesh.msh', 'mesh-hash'),
        ('cases/example/inputs/calibration-input.pb.json', 'receipt-hash')))
    backend = PalaceBackend()
    controls = backend.refinement_controls(measurement, Axis.INITIAL_MESH_SIZE)
    assert controls.parameter_value == 1.0
    assert not controls_message(controls.fixed.solver_controls).mesh_scale
    invariants = backend.refinement_inputs(measurement, Axis.LINEAR_SOLVER_TOLERANCE)
    assert invariants[0] == measurement.solver_inputs[0]
    assert len(invariants) == 3
    metadata_path = root / 'cases/example/inputs/calibration-input.pb.json'
    metadata = read_message(metadata_path, CalibrationInput())
    metadata.controls.mesh_size_edge_um = 2
    metadata.controls.mesh_scale = 0.25
    manifest.options.solver_controls.Pack(metadata.controls)
    write_message(metadata_path, metadata, replace=True)
    assert backend.refinement_controls(measurement, Axis.INITIAL_MESH_SIZE).parameter_value == 0.5
    assert backend.refinement_inputs(measurement, Axis.LINEAR_SOLVER_TOLERANCE) == invariants
    metadata.terminals[0].conductor_id = 'changed'
    write_message(metadata_path, metadata, replace=True)
    assert backend.refinement_inputs(measurement, Axis.LINEAR_SOLVER_TOLERANCE) != invariants
    manifest.options.CopyFrom(options_message(PalaceSolveOptions()))
    with pytest.raises(CalibrationError, match='immutable preparation receipt'):
        backend.refinement_controls(measurement, Axis.INITIAL_MESH_SIZE)


def test_refinement_statistics_require_actual_mesh_growth():
    from kpex_protobuf.kpex.calibration.qualification_pb2 import (
        CalibrationRefinementAxis as Axis, CalibrationRefinementLevel,
    )
    from klayout_pex_plugins.palace.protobuf.calibration_pb2 import CalibrationStatistics
    levels = [CalibrationRefinementLevel(parameter_value=size) for size in (2, 1, 0.5)]
    for level, count in zip(levels, (10, 20, 40)):
        level.solver_statistics.Pack(CalibrationStatistics(mesh_tetrahedra=count))
    backend = PalaceBackend()
    assert not backend.refinement_diagnostics(Axis.INITIAL_MESH_SIZE, levels)
    levels[-1].solver_statistics.Pack(CalibrationStatistics(mesh_tetrahedra=20))
    assert 'strictly increase' in ' '.join(backend.refinement_diagnostics(Axis.INITIAL_MESH_SIZE, levels))
    levels[1].parameter_value = 2
    assert 'strictly ordered' in ' '.join(backend.refinement_diagnostics(Axis.INITIAL_MESH_SIZE, levels))
    with pytest.raises(NotImplementedError):
        backend.refinement_diagnostics(Axis.ADAPTIVE_MESH_REFINEMENT, levels)



def test_unsupported_flux_geometry_keeps_energy_evidence_only(evidence):
    root, case, checkpoint, pattern = evidence
    metadata_path = root / 'cases/example/inputs/calibration-input.pb.json'
    metadata = read_message(metadata_path, CalibrationInput())
    metadata.surface_charge = False
    metadata.ClearField('flux_surfaces')
    write_message(metadata_path, metadata, replace=True)
    primary = root / case.primary_input_path
    config = json.loads(primary.read_text(encoding='utf-8'))
    del config['Boundaries']['Postprocessing']
    primary.write_text(json.dumps(config), encoding='utf-8')
    record = collect(evidence)
    assert record.status == SolverRunCaseResult.COLLECTED
    assert [item.derivation for item in record.evaluations] == [Derivation.FIELD_ENERGY]
    assert 'Surface charge is unavailable' in record.diagnostics[0]


@pytest.fixture
def enclosed_evidence(evidence):
    """Independent selected/diagnostic mapping, without running a mesh per mutation."""
    from klayout_pex_plugins.palace.surfaces import flux_configuration
    root, case, checkpoint, pattern = evidence
    path = root / 'cases/example/inputs/calibration-input.pb.json'
    metadata = read_message(path, CalibrationInput())
    metadata.controls.enclosing_surfaces.add(conductor_id=ENCLOSING_A.conductor_id,
                                            lateral_clearance_um=ENCLOSING_A.lateral_clearance_um,
                                            below_clearance_um=ENCLOSING_A.below_clearance_um,
                                            above_clearance_um=ENCLOSING_A.above_clearance_um)
    metadata.direct_flux_surfaces.extend(metadata.flux_surfaces)
    metadata.direct_flux_surfaces[0].index = 20
    selected = metadata.flux_surfaces[0]
    selected.boundary_attribute = 20
    selected.lower_bound.CopyFrom(CalibrationInput.PointUm(x=-.6, y=-.6, z=1.4))
    selected.upper_bound.CopyFrom(CalibrationInput.PointUm(x=.6, y=.6, z=2.6))
    write_message(path, metadata, replace=True)
    primary = root / case.primary_input_path
    config = json.loads(primary.read_text(encoding='utf-8'))
    config['Boundaries']['Postprocessing']['SurfaceFlux'] = flux_configuration(metadata)
    primary.write_text(json.dumps(config), encoding='utf-8')
    flux = root / 'cases/example/postpro/surface-F.csv'
    lines = flux.read_text(encoding='utf-8').splitlines()
    lines[0] += ', Φ_elec[20] (C)'
    # Deliberately different diagnostics must never enter the selected matrix.
    lines[1:] = [line + ', 99e-15' for line in lines[1:]]
    flux.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return evidence


ENCLOSED_OPTIONS = PalaceSolveOptions(enclosing_surfaces=(ENCLOSING_A,))


def test_collect_selected_surface_preserves_direct_diagnostics(enclosed_evidence):
    result = collect(enclosed_evidence, options=ENCLOSED_OPTIONS)
    assert result.status == SolverRunCaseResult.COLLECTED, result.diagnostics
    assert result.evaluations[1].native_matrix.rows[0].values[2] == pytest.approx(-1.2e-15, rel=1e-14, abs=0)
    assert 'direct conductor-surface diagnostics' in result.diagnostics[0]
    assert collect(enclosed_evidence, options=ENCLOSED_OPTIONS) == result


@pytest.mark.parametrize('defect', ['clearance', 'center', 'attribute', 'shared-attribute',
                                  'missing-diagnostic', 'diagnostic-index', 'bounds'])
def test_enclosing_receipt_cannot_relabel_native_evidence(enclosed_evidence, defect: str):
    root, case, checkpoint, pattern = enclosed_evidence
    path = root / 'cases/example/inputs/calibration-input.pb.json'
    metadata = read_message(path, CalibrationInput())
    options = ENCLOSED_OPTIONS
    if defect == 'clearance':
        metadata.controls.enclosing_surfaces[0].above_clearance_um *= 2
        # Requesting the changed receipt leaves its disagreement with the deck to detect.
        options = PalaceSolveOptions(enclosing_surfaces=(replace(ENCLOSING_A, above_clearance_um=.2),))
    elif defect == 'center':
        metadata.flux_surfaces[0].orientation_center.z += .01
    elif defect == 'attribute':
        metadata.flux_surfaces[0].boundary_attribute = 2
    elif defect == 'shared-attribute':
        metadata.flux_surfaces[1].boundary_attribute = 20
    elif defect == 'missing-diagnostic':
        del metadata.direct_flux_surfaces[0]
    elif defect == 'diagnostic-index':
        metadata.direct_flux_surfaces[0].index = 5
    else:
        metadata.terminals[0].ClearField('lower_bound')
    write_message(path, metadata, replace=True)
    result = collect(enclosed_evidence, options=options)
    assert result.status == SolverRunCaseResult.INVALID_RESULT
    assert 'other numerical controls than requested' not in ' '.join(result.diagnostics)
    assert not result.evaluations


def test_enclosing_clearances_remain_fixed_in_mesh_refinement(enclosed_evidence):
    from types import SimpleNamespace
    from kpex_protobuf.kpex.calibration.qualification_pb2 import CalibrationRefinementAxis as Axis
    from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene
    root, case, checkpoint, pattern = enclosed_evidence
    receipt = read_message(root / 'cases/example/inputs/calibration-input.pb.json', CalibrationInput())
    options = options_message(PalaceSolveOptions())
    options.solver_controls.Pack(receipt.controls)
    run = SimpleNamespace(manifest=CalibrationRunManifest(options=options, cases=[case]), root=root,
                          collection=SimpleNamespace(run_manifest=SimpleNamespace(path='manifest.json')))
    measurement = SimpleNamespace(run=run, pattern=pattern, scene=PEX25DScene())
    fixed = PalaceBackend().refinement_controls(measurement, Axis.INITIAL_MESH_SIZE).fixed
    assert controls_message(fixed.solver_controls).enclosing_surfaces == receipt.controls.enclosing_surfaces


@pytest.mark.parametrize('value', [None, 1e-6, 1e-2])
def test_collector_checks_estimator_control_presence_and_value(evidence, value):
    root, case, _, _ = evidence
    primary = root / case.primary_input_path
    receipt_path = primary.with_name('calibration-input.pb.json')
    metadata = read_message(receipt_path, CalibrationInput())
    config = json.loads(primary.read_text(encoding='utf-8'))
    linear = config['Solver']['Linear']
    if value is None:
        metadata.controls.ClearField('error_estimator_tolerance')
        del linear['EstimatorTol']
    else:
        metadata.controls.error_estimator_tolerance = value
        linear['EstimatorTol'] = value
    write_message(receipt_path, metadata, replace=True)
    primary.write_text(json.dumps(config), encoding='utf-8')
    options = PalaceSolveOptions(error_estimator_tolerance=value)
    record = collect(evidence, options=options)
    assert record.status == SolverRunCaseResult.COLLECTED, record.diagnostics
    # An unrecorded setting must not become trusted numerical evidence.
    if value is None:
        linear['EstimatorTol'] = 1e-2
    else:
        del linear['EstimatorTol']
    primary.write_text(json.dumps(config), encoding='utf-8')
    record = collect(evidence, options=options)
    assert record.status == SolverRunCaseResult.INVALID_RESULT
    assert 'error-estimator tolerance' in ' '.join(record.diagnostics)


@pytest.mark.parametrize('value', [1e-6, 0, float('nan'), True, None])
def test_collector_rejects_changed_estimator_tolerance(evidence, value):
    root, case, _, _ = evidence
    primary = root / case.primary_input_path
    config = json.loads(primary.read_text(encoding='utf-8'))
    config['Solver']['Linear']['EstimatorTol'] = value
    primary.write_text(json.dumps(config), encoding='utf-8')
    record = collect(evidence)
    assert record.status == SolverRunCaseResult.INVALID_RESULT
    assert 'error-estimator tolerance' in ' '.join(record.diagnostics)


@pytest.mark.parametrize('refinement', [{'MaxIts': 1}, {'MaxIts': -1}, {'MaxIts': True},
                                       {'MaxIts': 0.0}, {'MaxIts': '0'}, None])
def test_collector_rejects_adaptive_or_invalid_refinement(evidence, refinement):
    root, case, _, _ = evidence
    primary = root / case.primary_input_path
    config = json.loads(primary.read_text(encoding='utf-8'))
    config['Model']['Refinement'] = refinement
    primary.write_text(json.dumps(config), encoding='utf-8')
    record = collect(evidence)
    assert record.status == SolverRunCaseResult.INVALID_RESULT
    assert 'fixed mesh' in ' '.join(record.diagnostics)


def test_estimator_control_remains_fixed_during_each_refinement_axis(evidence):
    from types import SimpleNamespace
    from kpex_protobuf.kpex.calibration.qualification_pb2 import CalibrationRefinementAxis as Axis
    from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene
    root, case, _, pattern = evidence
    manifest = CalibrationRunManifest(options=options_message(PalaceSolveOptions()), cases=[case])
    run = SimpleNamespace(manifest=manifest, root=root, collection=SimpleNamespace(
        run_manifest=SimpleNamespace(path='manifest.json')), preparation=SimpleNamespace(domain_margin_grid=20))
    measurement = SimpleNamespace(run=run, pattern=pattern, scene=PEX25DScene())
    backend = PalaceBackend()
    for axis in (Axis.LINEAR_SOLVER_TOLERANCE, Axis.INITIAL_MESH_SIZE, Axis.DOMAIN_MARGIN, Axis.EXTERIOR_PADDING):
        fixed = controls_message(backend.refinement_controls(measurement, axis).fixed.solver_controls)
        assert fixed.error_estimator_tolerance == 1e-2


@pytest.mark.parametrize('defect', ['missing', 'padding', 'extent', 'grid', 'permittivity'])
def test_collector_rejects_inconsistent_numerical_domain(
        evidence: Tuple[Path, SolverRunCase, SolverRunCheckpoint, CalibrationCase], defect: str):
    root, case, _, _ = evidence
    path = (root / case.primary_input_path).with_name('calibration-input.pb.json')
    receipt = read_message(path, CalibrationInput())
    options = PalaceSolveOptions()
    if defect == 'missing':
        receipt.ClearField('domain')
    elif defect == 'padding':
        receipt.controls.exterior_padding_um = 1
        # Requesting the changed receipt leaves its disagreement with the domain to detect.
        options = PalaceSolveOptions(exterior_padding_um=1)
    elif defect == 'extent':
        receipt.domain.numerical_extent.lower_left.z -= 1
    elif defect == 'grid':
        receipt.domain.units.grid_numerator = 0
    else:
        receipt.domain.background_relative_permittivity = 0
    write_message(path, receipt, replace=True)
    record = collect(evidence, options=options)
    assert record.status == SolverRunCaseResult.INVALID_RESULT
    assert 'numerical domain' in ' '.join(record.diagnostics)


def test_exterior_refinement_changes_only_background_padding(
        evidence: Tuple[Path, SolverRunCase, SolverRunCheckpoint, CalibrationCase]):
    from types import SimpleNamespace
    from kpex_protobuf.kpex.calibration.qualification_pb2 import CalibrationRefinementAxis as Axis
    from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene
    from kpex.plugin_api.v1.electrostatic_domain import domain_geometry
    root, case, _, pattern = evidence
    path = (root / case.primary_input_path).with_name('calibration-input.pb.json')
    receipt = read_message(path, CalibrationInput())
    # A nonempty scene makes accidental normalization of physical extents visible.
    scene = PEX25DScene()
    scene.domain.box.lower_left.z = -200
    scene.domain.box.upper_right.x = 1000
    scene.domain.applied_margin.x = 500
    original = scene.SerializeToString(deterministic=True)
    backend = PalaceBackend()
    fixed = []
    for padding, applied in ((0, 0), (.0001, .001), (1, 1)):
        options = PalaceSolveOptions(exterior_padding_um=padding)
        receipt.controls.CopyFrom(controls_message(options_message(options).solver_controls))
        receipt.domain.CopyFrom(domain_geometry(receipt.domain.units,
            (-1000, -1000, 0), (1000, 1000, 10000), padding, 1))
        write_message(path, receipt, replace=True)
        manifest = CalibrationRunManifest(options=options_message(options), cases=[case])
        run = SimpleNamespace(manifest=manifest, root=root, collection=SimpleNamespace(
            run_manifest=SimpleNamespace(path='manifest.json')))
        measurement = SimpleNamespace(run=run, pattern=pattern, scene=scene)
        controls = backend.refinement_controls(measurement, Axis.EXTERIOR_PADDING)
        assert controls.parameter_value == applied
        assert controls.scene.SerializeToString(deterministic=True) == original
        assert scene.SerializeToString(deterministic=True) == original
        fixed.append(controls.fixed)
    assert fixed[0] == fixed[1] == fixed[2]


@pytest.mark.parametrize('values, valid', [((0, 1, 2), True), ((1, 1, 2), False),
                                         ((2, 1, 3), False), ((-1, 0, 1), False)])
def test_exterior_refinement_uses_distinct_applied_padding(values: Tuple[float, ...], valid: bool):
    from kpex_protobuf.kpex.calibration.qualification_pb2 import (
        CalibrationRefinementAxis as Axis, CalibrationRefinementLevel,
    )
    levels = [CalibrationRefinementLevel(parameter_value=value) for value in values]
    diagnostics = PalaceBackend.refinement_diagnostics(Axis.EXTERIOR_PADDING, levels)
    assert (not diagnostics) == valid


def test_required_refinements_separate_exterior_from_physical_truncation():
    from kpex_protobuf.kpex.calibration.qualification_pb2 import CalibrationRefinementAxis as Axis
    assert set(PalaceBackend.required_refinement_axes()) == {
        Axis.LINEAR_SOLVER_TOLERANCE, Axis.INITIAL_MESH_SIZE,
        Axis.DOMAIN_MARGIN, Axis.EXTERIOR_PADDING}
    assert Axis.DOMAIN_MARGIN in PalaceBackend.supported_refinement_axes()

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

"""Palace calibration execution, offline collection and refinement evidence."""

import hashlib
import json
from pathlib import Path
import re
from typing import List, Sequence, Tuple, TYPE_CHECKING

from google.protobuf.any_pb2 import Any
from google.protobuf.message import DecodeError

from kpex.plugin_api.v1.calibration import CalibrationError, RefinementControls, SolveOptions
from kpex.plugin_api.v1.calibration_artifacts import artifact_path, read_message, artifact_reference
from kpex_protobuf.kpex.calibration.solving_pb2 import (
    CalibrationCaseResult, CalibrationRunCase, CalibrationRunCheckpoint, CalibrationRunManifest, CalibrationSolveOptions,
)
from kpex_protobuf.kpex.calibration.preparation_pb2 import CalibrationCase
from kpex_protobuf.kpex.calibration.qualification_pb2 import CalibrationRefinementAxis as Axis, CalibrationRefinementLevel
from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import CapacitanceDerivation as Derivation
from kpex_protobuf.kpex.result.solver_execution_pb2 import SolverIdentity
from .options import PalaceSolveOptions, controls_message, options_message, options_from_message
from .protobuf.calibration_pb2 import CalibrationInput, CalibrationStatistics
from .results import PalaceResultError, read_matrix
from .surfaces import flux_configuration

if TYPE_CHECKING:
    from kpex.calibration.qualification_evidence import QualificationMeasurement


def _statistics(payload: Any) -> CalibrationStatistics:
    result = CalibrationStatistics()
    try:
        if not payload.Unpack(result):
            raise CalibrationError('Palace requires typed CalibrationStatistics')
    except DecodeError as exc:
        raise CalibrationError('Invalid Palace statistics payload') from exc
    return result


def _check_input_deck(primary: Path, metadata: CalibrationInput):
    """Check the external Palace format against the typed preparation receipt."""
    controls = metadata.controls
    from kpex.plugin_api.v1.electrostatic_domain import validate_domain_geometry
    from kpex.plugin_api.v1 import ExportError
    try:
        validate_domain_geometry(metadata.domain, controls.exterior_padding_um)
    except ExportError as exc:
        raise CalibrationError(f'Invalid Palace numerical domain: {exc}') from exc
    options = CalibrationSolveOptions(jobs=1, threads_per_job=1, solver_timeout_seconds=1)
    options.solver_controls.Pack(controls)
    options_from_message(options)
    try:
        config = json.loads(primary.read_text(encoding='utf-8'))
        linear = config['Solver']['Linear']
        if (config['Problem']['Type'] != 'Electrostatic' or config['Model']['Mesh'] != 'mesh.msh'
                or config['Model']['L0'] != 1e-6 or config['Solver']['Order'] != controls.polynomial_order
                or linear['Type'] != 'BoomerAMG' or linear['KSPType'] != 'CG'
                or linear['Tol'] != controls.linear_solver_tolerance
                or linear['MaxIts'] != controls.linear_solver_max_iterations):
            raise CalibrationError('Palace input deck differs from its recorded numerical controls')
        explicit_estimator = controls.HasField('error_estimator_tolerance')
        if (('EstimatorTol' in linear) != explicit_estimator or (explicit_estimator and (
                isinstance(linear['EstimatorTol'], bool)
                or linear['EstimatorTol'] != controls.error_estimator_tolerance))):
            raise CalibrationError('Palace error-estimator tolerance differs from its recorded control')
        refinement = config['Model'].get('Refinement', {})
        if not isinstance(refinement, dict) or type(refinement.get('MaxIts', 0)) is not int \
                or refinement.get('MaxIts', 0) != 0:
            raise CalibrationError('Palace calibration requires a fixed mesh; adaptive refinement is unsupported')
        from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import ElectrostaticBoundaryConditions as Boundary
        boundaries = config['Boundaries']
        selected = 'Ground' if controls.outer_boundary == Boundary.GROUND else 'ZeroCharge'
        other = 'ZeroCharge' if selected == 'Ground' else 'Ground'
        exterior = boundaries[selected]['Attributes']
        tags = {terminal.index for terminal in metadata.terminals}
        terminals = boundaries['Terminal']
        if (metadata.outer_boundary != controls.outer_boundary or other in boundaries or not exterior
                or tags.intersection(exterior) or len(terminals) != len(tags)
                or {item['Index'] for item in terminals} != tags
                or any(item['Attributes'] != [item['Index']] for item in terminals)):
            raise CalibrationError('Palace input boundary conditions or terminals differ from the preparation')
        fluxes = boundaries.get('Postprocessing', {}).get('SurfaceFlux', [])
        expected_fluxes = flux_configuration(metadata)
        if fluxes != expected_fluxes or any(
                isinstance(item['Index'], bool) or any(isinstance(v, bool) for v in item['Attributes'])
                or any(isinstance(v, bool) for v in item['Center']) for item in fluxes):
            raise CalibrationError('Palace flux measurements differ from their recorded integration surfaces')
        if any(s.boundary_attribute in exterior for s in metadata.flux_surfaces):
            raise CalibrationError('Palace charge integration cannot use the exterior boundary')
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
        raise CalibrationError(f"Cannot validate Palace input deck '{primary}': {exc}") from exc


def _collect(case: CalibrationRunCase, checkpoint: CalibrationRunCheckpoint, pattern: CalibrationCase,
             root: Path, version: str) -> CalibrationCaseResult:
    primary = artifact_path(root, case.primary_input_path)
    metadata_path = primary.with_name('calibration-input.pb.json')
    if metadata_path.relative_to(root).as_posix() not in {item.path for item in case.inputs}:
        raise CalibrationError('Palace terminal mapping is absent from the saved inputs')
    metadata = read_message(metadata_path, CalibrationInput())
    _check_input_deck(primary, metadata)
    terminals = {terminal.index: terminal.conductor_id for terminal in metadata.terminals}
    if len(terminals) != len(metadata.terminals):
        raise CalibrationError('Palace input repeats a terminal index')
    outputs = {item.artifact.path for item in checkpoint.outputs}

    def output(name: str) -> Path:
        relative = f'cases/{case.case_id}/postpro/{name}'
        if relative not in outputs:
            raise CalibrationError(f"Missing declared Palace output '{relative}'")
        return artifact_path(root, relative)

    numerical = output('palace.json')
    try:
        native_report = json.loads(numerical.read_text(encoding='utf-8'))
        if native_report['GitTag'] != version:
            raise CalibrationError('Palace native report version differs from the recorded executable')
        problem, linear = native_report['Problem'], native_report['LinearSolver']
        counts = [problem['MeshElements'], problem['DegreesOfFreedom'], linear['TotalSolves']]
        if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in counts):
            raise CalibrationError('Palace native counts must be positive integers')
        if problem['MeshElements'] != metadata.mesh_statistics.mesh_tetrahedra or linear['TotalSolves'] != len(terminals):
            raise CalibrationError('Palace native mesh or solve count differs from the declared experiment')
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
        raise CalibrationError(f"Cannot read Palace numerical report '{numerical}': {exc}") from exc
    log = artifact_path(root, case.log_path)
    text = log.read_text(encoding='utf-8', errors='replace')
    converged = re.findall(r'^PCG solver converged in [0-9]+ iterations?\b', text, flags=re.MULTILINE)
    if 'did NOT converge' in text or len(converged) != len(terminals):
        raise CalibrationError('Palace did not report converged linear solves for every terminal')
    record = CalibrationCaseResult(status=CalibrationCaseResult.COLLECTED, primary_derivation=Derivation.FIELD_ENERGY)
    statistics = CalibrationStatistics()
    statistics.CopyFrom(metadata.mesh_statistics)
    statistics.degrees_of_freedom = problem['DegreesOfFreedom']
    record.solver_statistics.Pack(statistics)
    sources = [(Derivation.FIELD_ENERGY, output('terminal-C.csv'), None)]
    if metadata.surface_charge:
        sources.append((Derivation.SURFACE_CHARGE, output('surface-F.csv'), output('terminal-V.csv')))
    else:
        record.diagnostics.append('Surface charge is unavailable: outward flux orientation requires single rectangular conductor prisms')
    for derivation, matrix_path, voltage_path in sources:
        native, measured = read_matrix(matrix_path, terminals, list(pattern.measurement.conductor_order),
                                       pattern.measurement.reference.profile, metadata.outer_boundary,
                                       excitation_path=voltage_path,
                                       flux_indices=({s.terminal_index: s.index for s in metadata.flux_surfaces}
                                                     if voltage_path is not None else None),
                                       declared_flux_indices=({s.index for s in (*metadata.flux_surfaces, *metadata.direct_flux_surfaces)}
                                                              if voltage_path is not None else None))
        evaluation = record.evaluations.add(derivation=derivation, native_matrix=native, measured_matrix=measured)
        evaluation.source_artifacts.append(artifact_reference(matrix_path, root))
        if voltage_path is not None:
            evaluation.source_artifacts.append(artifact_reference(voltage_path, root))
        evaluation.source_artifacts.extend(artifact_reference(path, root) for path in (numerical, log))
    if metadata.direct_flux_surfaces:
        record.diagnostics.append('Selected enclosing-surface charges; direct conductor-surface diagnostics are retained in surface-F.csv with the typed input mapping')
    return record


class PalaceCalibrationBackend:
    @classmethod
    def solver_name(cls) -> str:
        return 'palace'

    def default_executable(self) -> str:
        return 'palace'

    def default_options(self) -> PalaceSolveOptions:
        return PalaceSolveOptions()

    def options_message(self, options: SolveOptions) -> CalibrationSolveOptions:
        return options_message(options)

    def options_from_message(self, options: CalibrationSolveOptions) -> PalaceSolveOptions:
        return options_from_message(options)

    def solver_identity(self, executable: str) -> SolverIdentity:
        from .execution import solver_identity
        return solver_identity(executable)

    def prepare_case(self, scene: PEX25DScene, directory: Path, options: PalaceSolveOptions,
                     solver: SolverIdentity, case: CalibrationRunCase) -> Tuple[List[Path], Path]:
        from .execution import prepare_case
        return prepare_case(scene, directory, options, case)

    def execution_arguments(self, case: CalibrationRunCase, solver: SolverIdentity, root: Path,
                            options: PalaceSolveOptions) -> Tuple[str, ...]:
        primary = artifact_path(root, case.primary_input_path)
        # solver_identity resolves the native binary, avoiding launcher/MPI ambiguity.
        return (solver.executable_path, str(primary))

    @classmethod
    def required_refinement_axes(cls) -> Tuple[int, ...]:
        return (Axis.LINEAR_SOLVER_TOLERANCE, Axis.INITIAL_MESH_SIZE,
                Axis.DOMAIN_MARGIN, Axis.EXTERIOR_PADDING)

    @classmethod
    def supported_refinement_axes(cls) -> Tuple[int, ...]:
        return cls.required_refinement_axes()

    def validate_run(self, manifest: CalibrationRunManifest, *, qualification: bool):
        if manifest.solver.name.rsplit(':', 1)[-1] != self.solver_name():
            raise CalibrationError('Palace backend received a different solver identity')
        options_from_message(manifest.options)
        if qualification and not manifest.solver.version:
            raise CalibrationError('Palace qualification requires its recorded version')

    def collect_result(self, case: CalibrationRunCase, checkpoint: CalibrationRunCheckpoint,
                       pattern: CalibrationCase, root: Path, version: str, record: CalibrationCaseResult):
        try:
            result = _collect(case, checkpoint, pattern, root, version)
        except (CalibrationError, PalaceResultError, OSError) as exc:
            record.status = CalibrationCaseResult.INVALID_RESULT
            record.diagnostics.append(str(exc))
            return
        record.status = result.status
        record.primary_derivation = result.primary_derivation
        record.evaluations.extend(result.evaluations)
        record.diagnostics.extend(result.diagnostics)
        record.solver_statistics.CopyFrom(result.solver_statistics)

    def verify_result(self, case: CalibrationRunCase, checkpoint: CalibrationRunCheckpoint,
                      pattern: CalibrationCase, root: Path, record: CalibrationCaseResult, version: str):
        try:
            actual = _collect(case, checkpoint, pattern, root, version)
        except (PalaceResultError, OSError) as exc:
            raise CalibrationError(f"Cannot verify Palace case '{record.case_id}': {exc}") from exc
        if (record.status != actual.status or record.primary_derivation != actual.primary_derivation
                or record.evaluations != actual.evaluations or record.solver_statistics != actual.solver_statistics
                or record.diagnostics != actual.diagnostics):
            raise CalibrationError(f"Collected Palace result '{record.case_id}' differs from its native evidence")

    def refinement_controls(self, measurement: 'QualificationMeasurement', axis: int) -> RefinementControls:
        fixed = CalibrationSolveOptions()
        fixed.CopyFrom(measurement.run.manifest.options)
        fixed.ClearField('jobs')
        fixed.ClearField('solver_timeout_seconds')
        controls = controls_message(fixed.solver_controls)
        run = measurement.run
        case = next(item for item in run.manifest.cases if item.case_id == measurement.pattern.id)
        root = (run.root / run.collection.run_manifest.path).parent
        primary = artifact_path(root, case.primary_input_path)
        metadata = read_message(primary.with_name('calibration-input.pb.json'), CalibrationInput())
        if metadata.controls != controls:
            raise CalibrationError('Palace run controls differ from its immutable preparation receipt')
        _check_input_deck(primary, metadata)
        scene = PEX25DScene()
        scene.CopyFrom(measurement.scene)
        match axis:
            case Axis.LINEAR_SOLVER_TOLERANCE:
                value = controls.linear_solver_tolerance
                controls.ClearField('linear_solver_tolerance')
            case Axis.INITIAL_MESH_SIZE:
                value = controls.mesh_size_edge_um * controls.mesh_scale
                controls.ClearField('mesh_scale')
            case Axis.EXTERIOR_PADDING:
                from kpex.plugin_api.v1.electrostatic_domain import grid_um
                value = float(metadata.domain.exterior_padding_grid * grid_um(metadata.domain.units))
                controls.ClearField('exterior_padding_um')
                # Physical geometry stays byte-for-byte identical for this axis.
            case Axis.DOMAIN_MARGIN:
                value = measurement.run.preparation.domain_margin_grid
                scene.domain.ClearField('box')
                scene.domain.ClearField('applied_margin')
            case _:
                raise NotImplementedError(f'Palace calibration refinement axis {axis}')
        fixed.solver_controls.Pack(controls)
        return RefinementControls(value, fixed, scene, True)

    @classmethod
    def refinement_statistics(cls, record: CalibrationCaseResult) -> Any:
        payload = Any()
        payload.Pack(_statistics(record.solver_statistics))
        return payload

    @classmethod
    def refinement_inputs(cls, measurement: 'QualificationMeasurement', axis: int) -> Tuple[Tuple[str, str], ...]:
        if axis not in cls.supported_refinement_axes():
            raise NotImplementedError(f'Palace refinement inputs for axis {axis}')
        if axis == Axis.LINEAR_SOLVER_TOLERANCE:
            # The deck and typed receipt change tolerance. Other controls and
            # conductor identities are checked semantically; the mesh stays exact.
            retained = tuple(item for item in measurement.solver_inputs if item[0].endswith('/mesh.msh'))
            if len(retained) != 1:
                raise CalibrationError('Palace linear-tolerance refinement requires one declared mesh')
            run = measurement.run
            case = next(item for item in run.manifest.cases if item.case_id == measurement.pattern.id)
            root = (run.root / run.collection.run_manifest.path).parent
            path = artifact_path(root, case.primary_input_path).with_name('calibration-input.pb.json')
            receipt = read_message(path, CalibrationInput())
            receipt.ClearField('controls')
            digest = hashlib.sha256(receipt.SerializeToString(deterministic=True)).hexdigest()
            primary = artifact_path(root, case.primary_input_path)
            config = json.loads(primary.read_text(encoding='utf-8'))
            del config['Solver']['Linear']['Tol']
            native_digest = hashlib.sha256(json.dumps(config, sort_keys=True, allow_nan=False).encode('utf-8')).hexdigest()
            return (*retained, (path.relative_to(root).as_posix(), digest),
                    (case.primary_input_path, native_digest))
        return ()

    @classmethod
    def refinement_diagnostics(cls, axis: int, levels: Sequence[CalibrationRefinementLevel]) -> List[str]:
        if axis not in cls.supported_refinement_axes():
            raise NotImplementedError(f'Palace refinement diagnostics for axis {axis}')
        messages = []
        values = [level.parameter_value for level in levels]
        increasing = axis in (Axis.DOMAIN_MARGIN, Axis.EXTERIOR_PADDING)
        invalid = any(value < 0 if axis == Axis.EXTERIOR_PADDING else value <= 0 for value in values)
        if invalid or any(
                not (left < right if increasing else left > right) for left, right in zip(values, values[1:])):
            sign = 'nonnegative' if axis == Axis.EXTERIOR_PADDING else 'positive'
            messages.append(f'Refinement controls must be {sign} and strictly ordered from coarse to fine')
        if axis == Axis.INITIAL_MESH_SIZE:
            counts = [_statistics(level.solver_statistics).mesh_tetrahedra for level in levels]
            if not all(counts) or any(left >= right for left, right in zip(counts, counts[1:])):
                messages.append('Observed tetrahedron counts must be present and strictly increase')
        return messages


def create_calibration_backend() -> PalaceCalibrationBackend:
    return PalaceCalibrationBackend()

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

"""Identify the actual Palace binary and prepare declared calibration inputs."""

import json
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
from typing import Dict, List, Tuple

from kpex.plugin_api.v1.calibration import CalibrationError
from kpex.plugin_api.v1.calibration_artifacts import sha256_file, write_message
from kpex.plugin_api.v1 import require_scene_capabilities, scene_solids, solver_body_names, SolidKind
from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene
from kpex_protobuf.kpex.calibration.solving_pb2 import CalibrationRunCase
from kpex_protobuf.kpex.result.solver_execution_pb2 import SolverIdentity, SolverArtifactRole as Role
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import ElectrostaticBoundaryConditions as Boundary
from .options import PalaceSolveOptions, controls_message, options_message
from .protobuf.calibration_pb2 import CalibrationInput


def _version(path: Path, *, launcher: bool) -> str:
    command = [str(path), *(['-serial'] if launcher else []), '--version']
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        raise CalibrationError(f"Cannot identify Palace executable '{path}': {exc}") from exc
    if result.returncode:
        raise CalibrationError(f"Palace version detection failed for '{path}': {result.stderr}")
    return result.stdout + result.stderr


def solver_identity(executable: str) -> SolverIdentity:
    located = shutil.which(executable)
    if located is None:
        raise CalibrationError(f"Palace executable '{executable}' was not found")
    path = Path(located).resolve()
    with path.open('rb') as stream:
        launcher = stream.read(2) == b'#!'
    if launcher:
        # Palace's official launcher prints its actual command. Select and hash
        # that binary, then execute it directly; hashing only the wrapper would
        # not identify the numerical implementation used by the experiment.
        text = _version(path, launcher=True)
        commands = [shlex.split(line[3:]) for line in text.splitlines() if line.startswith('>> ')]
        if len(commands) != 1 or len(commands[0]) != 2 or commands[0][1] != '--version':
            raise CalibrationError('Cannot identify the binary behind the Palace launcher; supply the Palace binary path')
        located = shutil.which(commands[0][0])
        if located is None:
            raise CalibrationError('Palace launcher reported an unavailable binary')
        path = Path(located).resolve()
        with path.open('rb') as stream:
            if stream.read(2) == b'#!':
                raise CalibrationError('Palace launcher must resolve to a native binary')
    before = sha256_file(path)
    text = _version(path, launcher=False)
    versions = re.findall(r'^Palace version:\s*(\S+)\s*$', text, flags=re.MULTILINE)
    if len(versions) != 1 or sha256_file(path) != before:
        raise CalibrationError('Palace version is ambiguous or its executable changed during detection')
    return SolverIdentity(name='palace', version=versions[0], executable_path=str(path), executable_sha256=before,
                          operating_system=platform.system(), architecture=platform.machine(),
                          operating_system_release=platform.release())


def _flux_centers(scene: PEX25DScene) -> Dict[str, List[float]]:
    """Outward normal orientation for single rectangular prisms only.

    A bounding-box centroid is not an interior point for arbitrary concave or
    disconnected conductors. Such scenes still get energy matrices, without
    silently claiming that their surface charge was measured with valid normals.
    """
    solids = scene_solids(scene, field_margin_um=0)
    names = solver_body_names(scene)
    centers = {}
    for solid in solids.solids:
        match solid.kind:
            case SolidKind.DIELECTRIC:
                continue
            case SolidKind.GROUND_PLANE | SolidKind.CONDUCTOR:
                pass
            case _:
                raise NotImplementedError(f'Palace flux orientation for solid kind {solid.kind}')
        label = names[solid.body]
        if label in centers or len(solid.prisms) != 1:
            return {}
        prism = solid.prisms[0]
        polygons = list(prism.region.each())
        if len(polygons) != 1 or not polygons[0].is_box():
            return {}
        box = polygons[0].bbox()
        scale = float(solids.grid_um)
        centers[label] = [(box.left + box.right) * scale / 2,
                          (box.bottom + box.top) * scale / 2,
                          (prism.zlow + prism.zhigh) * scale / 2]
    return centers


def prepare_case(scene: PEX25DScene, directory: Path, options: PalaceSolveOptions,
                 case: CalibrationRunCase) -> Tuple[List[Path], Path]:
    from klayout_pex_plugins.gmsh import write_mesh
    from .exporter import PalaceExporterOptions, PalaceSceneExporter, palace_config
    require_scene_capabilities(PalaceSceneExporter(), scene, 'palace')
    settings = PalaceExporterOptions(mesh_size_edge_um=options.mesh_size_edge_um * options.mesh_scale,
                                    mesh_size_max_um=options.mesh_size_max_um * options.mesh_scale,
                                    order=options.polynomial_order,
                                    outer_boundary='ground' if options.outer_boundary == Boundary.GROUND else 'zero_charge',
                                    linear_tol=options.linear_solver_tolerance,
                                    linear_max_iterations=options.linear_solver_max_iterations)
    centers = _flux_centers(scene)
    mesh = write_mesh(scene, settings, str(directory))
    config = palace_config(mesh, settings)
    config['Problem']['Output'] = '../postpro'
    metadata = CalibrationInput(outer_boundary=options.outer_boundary,
                                controls=controls_message(options_message(options).solver_controls))
    metadata.mesh_statistics.mesh_nodes = mesh.node_count
    metadata.mesh_statistics.mesh_tetrahedra = mesh.tetrahedron_count
    for group in mesh.terminals:
        metadata.terminals.add(index=group.tag, conductor_id=group.name)
    metadata.surface_charge = bool(centers) and set(centers) == {group.name for group in mesh.terminals}
    if metadata.surface_charge:
        config['Boundaries']['Postprocessing'] = {'SurfaceFlux': [
            {'Index': group.tag, 'Attributes': [group.tag], 'Type': 'Electric', 'Center': centers[group.name]}
            for group in mesh.terminals]}
    config_path = directory / 'config.json'
    config_path.write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
    metadata_path = write_message(directory / 'calibration-input.pb.json', metadata)
    reports = [('terminal-C.csv', Role.NUMERICAL_REPORT), ('palace.json', Role.NUMERICAL_REPORT)]
    if metadata.surface_charge:
        reports.extend([('surface-F.csv', Role.NUMERICAL_REPORT), ('terminal-V.csv', Role.EXCITATION)])
    for name, role in reports:
        case.outputs.add(path=f'cases/{case.case_id}/postpro/{name}', role=role, required=True)
    case.outputs.add(path=f'cases/{case.case_id}/postpro/config_resolved.json',
                     role=Role.RESOLVED_CONFIGURATION, required=False)
    return [config_path, metadata_path, *(Path(path) for path in mesh.paths)], config_path

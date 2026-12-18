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

"""Typed mesh capabilities and independent reference geometry for ground openings."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from typing import Any, List
from unittest.mock import patch

import pytest

from kpex import pex25d
from kpex.plugin_api.v1 import SceneCapability
from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene
from klayout_pex_plugins.gmsh import GmshSceneExporter
from klayout_pex_plugins.palace.exporter import PalaceSceneExporter
from .conftest import DATA


def scene(floating: bool = False, reference: bool = False) -> Any:
    text = (DATA/'ground_cutout.pex25d').read_text(encoding='utf-8')
    if floating:
        text = text.replace('CONDUCTOR pin signal', 'CONDUCTOR VSS FLOATING')
        text = text.replace('CONDUCTOR pin LAYER', 'CONDUCTOR VSS LAYER')
    result = pex25d.resolve(pex25d.read_text(text.encode('utf-8')))
    if reference:
        # The resolved-scene contract permits no ground plane. Independently
        # describe its finite reference frame as a metal polygon with a hole.
        result.ClearField('ground_plane')
        layer = result.layers.add(name='bulk', zlow=-400, zhigh=0)
        layer.kind = layer.RESOLVED_LAYER_KIND_METAL
        frame = type(result.conductors[0])(name='reference', net='VSS')
        polygon = frame.regions.add(layer='bulk').polygons.add()
        for x, y in [(-3000, -3000), (3000, -3000), (3000, 3000), (-3000, 3000)]:
            polygon.outer.points.add(x=x, y=y)
        hole = polygon.holes.add()
        for x, y in [(-1000, -1000), (-1000, 2000), (2000, 2000), (2000, -1000)]:
            hole.points.add(x=x, y=y)
        result.conductors.insert(0, frame)
    return result


def export(scene: Any, directory: Path) -> List[str]:
    return pex25d.export_with_backend(PalaceSceneExporter(), scene, 'palace', str(directory),
                                      options={'mesh_size_edge_um': .2, 'mesh_size_max_um': 2.0})


@pytest.mark.parametrize('capabilities', [None, Ellipsis, frozenset(),
    frozenset({'ground-cutouts', 'electrical-identity'}), frozenset({SceneCapability.GROUND_CUTOUTS}),
    set(SceneCapability), frozenset({SceneCapability.GROUND_CUTOUTS, 'electrical-identity'})])
@pytest.mark.parametrize('direct', [False, True])
def test_old_or_incomplete_mesh_backend_rejects_new_semantics_before_output(
        tmp_path: Path, capabilities: Any, direct: bool):
    with patch.object(GmshSceneExporter, 'supported_capabilities', return_value=capabilities), patch(
            'klayout_pex_plugins.palace.exporter.write_mesh') as mesh:
        with pytest.raises(pex25d.ExportError, match='does not support required scene capabilities'):
            if direct:
                PalaceSceneExporter().export(scene(), output_dir_path=str(tmp_path/'output'))
            else:
                export(scene(), tmp_path/'output')
        mesh.assert_not_called()
    assert not (tmp_path/'output').exists()


@pytest.mark.parametrize('floating', [False, True])
def test_deck_preserves_reference_and_floating_identity(tmp_path: Path, floating: bool):
    original = scene(floating)
    before = original.SerializeToString(deterministic=True)
    paths = export(original, tmp_path)
    groups = json.loads(Path(paths[2]).read_text(encoding='utf-8'))
    assert [group['name'] for group in groups['terminals']] == [
        'VSS', 'FLOATING:VSS' if floating else 'signal']
    config = json.loads(Path(paths[0]).read_text(encoding='utf-8'))
    assert config['Boundaries']['Terminal'] == [
        {'Index': group['tag'], 'Attributes': [group['tag']]} for group in groups['terminals']]
    if floating:
        assert paths[3:] == [str(tmp_path/'body_names.json')]
        body_map = json.loads(Path(paths[3]).read_text(encoding='utf-8'))
        assert body_map['ground_net'] == 'VSS'
        assert {'kind': 'floating-body', 'name': 'VSS', 'solver_name': 'FLOATING:VSS'} in body_map['bodies']
    else:
        assert len(paths) == 3
    assert original.SerializeToString(deterministic=True) == before


def test_reference_contact_remains_one_electrical_terminal(tmp_path: Path):
    original = scene()
    original.ground_plane.ClearField('cutouts')
    original.conductors[0].net = 'VSS'
    paths = export(original, tmp_path)
    groups = json.loads(Path(paths[2]).read_text(encoding='utf-8'))
    assert [group['name'] for group in groups['terminals']] == ['VSS']


def solve(directory: Path) -> List[List[float]]:
    import csv
    result = subprocess.run(['palace', '-serial', 'config.json'], cwd=directory, capture_output=True,
                            text=True, encoding='utf-8', errors='replace', timeout=120)
    assert result.returncode == 0, result.stdout+result.stderr
    with (directory/'postpro/terminal-Cm.csv').open(encoding='utf-8') as stream:
        return [[float(value) for value in row[1:]] for row in list(csv.reader(stream))[1:]]


@pytest.mark.skipif(shutil.which('palace') is None, reason='Palace is not installed')
@pytest.mark.parametrize('floating', [False, True])
def test_actual_solver_matches_explicit_finite_reference_frame(tmp_path: Path, floating: bool):
    results = []
    for reference in (False, True):
        directory = tmp_path/('reference' if reference else 'cutout')
        export(scene(floating, reference), directory)
        results.append(solve(directory))
    assert all(len(rows) == 2 and all(len(row) == 2 for row in rows) for rows in results)
    for rows in results:
        assert rows[0][1] > 0 and rows[1][0] > 0
        assert rows[0][1] == pytest.approx(rows[1][0], rel=1e-6, abs=0)
    # The two geometry descriptions represent the same finite body and opening.
    # Allow only small finite-mesh differences, not a changed electrical model.
    for actual, expected in zip(results[0], results[1]):
        assert actual == pytest.approx(expected, rel=2e-3, abs=0)


def test_capabilities_are_available_without_constructing_exporter():
    with patch.object(PalaceSceneExporter, '__init__', side_effect=AssertionError('constructed')):
        assert PalaceSceneExporter.supported_capabilities() == frozenset({
            SceneCapability.GROUND_CUTOUTS, SceneCapability.ELECTRICAL_IDENTITY,
            SceneCapability.FINITE_REFERENCE, SceneCapability.DIELECTRIC_SLABS,
            SceneCapability.DIELECTRIC_SLAB_FOOTPRINTS})


@pytest.mark.parametrize('declaration', [None, frozenset(SceneCapability)])
def test_noncallable_mesh_declaration_advertises_no_capabilities(declaration: Any):
    with patch.object(GmshSceneExporter, 'supported_capabilities', declaration):
        assert PalaceSceneExporter.supported_capabilities() == frozenset()


def test_backend_accounting_support_is_not_forwarded():
    with patch.object(GmshSceneExporter, 'supported_capabilities', return_value=frozenset(SceneCapability)):
        assert PalaceSceneExporter.supported_capabilities() == frozenset({
            SceneCapability.GROUND_CUTOUTS, SceneCapability.ELECTRICAL_IDENTITY,
            SceneCapability.FINITE_REFERENCE, SceneCapability.DIELECTRIC_SLABS,
            SceneCapability.DIELECTRIC_SLAB_FOOTPRINTS})


@pytest.mark.parametrize('direct', [False, True])
def test_accounting_is_rejected_before_output(tmp_path: Path, direct: bool):
    from kpex_protobuf.kpex.pex25d.pex25d_capabilities_pb2 import REQUIRED_CAPABILITY_CAPACITANCE_ACCOUNTING
    original = scene()
    original.required_capabilities.append(REQUIRED_CAPABILITY_CAPACITANCE_ACCOUNTING)
    before = original.SerializeToString(deterministic=True)
    directory = tmp_path/'unsupported'
    with pytest.raises(pex25d.ExportError, match='capacitance-accounting'):
        if direct:
            PalaceSceneExporter().export(original, output_dir_path=str(directory))
        else:
            pex25d.export_with_backend(PalaceSceneExporter(), original, 'palace', str(directory))
    assert not directory.exists()
    assert original.SerializeToString(deterministic=True) == before


def finite_board(*, expanded: bool = True) -> PEX25DScene:
    enclosure = '-2 -2 -4 UR 8 8 4'
    window = '0 0 -2 UR 6 6 2' if expanded else enclosure
    source = f"""PEX25D 1.0 REQUIRES CAPABILITIES FINITE_REFERENCE,DIELECTRIC_SLABS
UNITS LENGTH um GRID 0.1
ELECTRICAL_REFERENCE NET return EXTERIOR GROUNDED LL {enclosure}
DIELECTRIC_BACKGROUND air PERMITTIVITY 1
DIELECTRIC_SLAB core PERMITTIVITY 4.5 Z_OFFSETS -1 0
METAL foil Z_OFFSETS 0 1
CONDUCTOR A SIG
CONDUCTOR B return
CONDUCTOR C FLOATING
BOX CONDUCTOR A LAYER foil LL 0 0 UR 1 5
BOX CONDUCTOR B LAYER foil LL 4 0 UR 5 5
BOX CONDUCTOR C LAYER foil LL 2 2 UR 3 3
DOMAIN_BOX LL {window}
"""
    return pex25d.resolve(pex25d.read_text(source.encode('utf-8')), strict=True)


@pytest.mark.parametrize('expanded', [False, True], ids=['default-controls', 'explicit-ground'])
def test_calibration_rejects_finite_reference_before_meshing(tmp_path: Path, expanded: bool):
    from kpex.plugin_api.v1.calibration import CalibrationError
    from kpex_protobuf.kpex.calibration.solving_pb2 import CalibrationRunCase
    from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import ElectrostaticBoundaryConditions as Boundary
    from kpex_protobuf.kpex.result.solver_execution_pb2 import SolverIdentity
    from klayout_pex_plugins.palace.calibration import PalaceCalibrationBackend
    from klayout_pex_plugins.palace.options import PalaceSolveOptions

    # Default controls would replace coincident grounded walls with zero flux.
    # Explicit grounding still cannot reproduce an enlarged enclosure from padding.
    board = finite_board(expanded=expanded)
    backend = PalaceCalibrationBackend()
    options = PalaceSolveOptions(outer_boundary=Boundary.GROUND) if expanded else backend.default_options()
    case = CalibrationRunCase(case_id='board', log_path='cases/board/solver.log')
    directory = tmp_path/'cases/board/inputs'
    with pytest.raises(CalibrationError, match='ELECTRICAL_REFERENCE'):
        backend.prepare_case(board, directory, options, SolverIdentity(), case)
    assert not directory.exists()
    assert not case.outputs


def test_pcb_ground_is_a_terminal_and_only_the_enclosure_is_grounded(tmp_path: Path):
    board = finite_board()
    exporter = PalaceSceneExporter()
    output = str(tmp_path/'deck')
    with pytest.raises(pex25d.ExportError, match='outer_boundary'):
        exporter.export(board, output_dir_path=output, options={'outer_boundary': 'zero_charge'})
    assert not Path(output).exists()
    paths = exporter.export(board, output_dir_path=output, options={'mesh_size_edge_um': .5})
    config = json.loads(Path(paths[0]).read_text(encoding='utf-8'))
    groups = json.loads(Path(paths[2]).read_text(encoding='utf-8'))
    assert config['Model']['L0'] == 1e-6
    mapping = json.loads(Path(paths[3]).read_text(encoding='utf-8'))
    assert mapping['ground_net'] == 'return'
    assert [body['name'] for body in mapping['bodies'] if body['kind'] == 'floating-body'] == ['C']
    assert [item['name'] for item in groups['terminals']] == ['SIG', 'return', 'C']
    assert config['Boundaries'] == {
        'Terminal': [{'Index': n, 'Attributes': [n]} for n in (1, 2, 3)],
        'Ground': {'Attributes': [4]},
    }

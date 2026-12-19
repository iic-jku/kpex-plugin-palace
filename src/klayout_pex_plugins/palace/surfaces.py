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

"""Plan and record oriented charge-integration surfaces for rectangular bodies."""

import math
from typing import Any, Dict, List, Sequence, Tuple, TYPE_CHECKING

from kpex.plugin_api.v1.field_solver import FieldSolverError
from .options import EnclosingSurfaceOptions
from .protobuf.calibration_pb2 import CalibrationInput

if TYPE_CHECKING:
    from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene
    from klayout_pex_plugins.gmsh import BoxPartition, MeshResult

Coordinates = Tuple[float, float, float]
Bounds = Tuple[Coordinates, Coordinates]


def rectangular_bounds(scene: 'PEX25DScene') -> Dict[str, Bounds]:
    """Return bounds only when every centroid is a valid outward-normal witness.

    A bounding-box centroid need not be inside a concave or disconnected body.
    Such scenes retain energy-only results unless enclosing surfaces are requested,
    in which case preparation must reject the unsupported geometry.
    """
    from kpex.plugin_api.v1 import scene_solids, solver_body_names, SolidKind
    solids = scene_solids(scene, field_margin_um=0)
    names = solver_body_names(scene)
    bounds = {}
    for solid in solids.solids:
        match solid.kind:
            case SolidKind.DIELECTRIC:
                continue
            case SolidKind.GROUND_PLANE | SolidKind.CONDUCTOR:
                pass
            case _:
                raise NotImplementedError(f'Palace flux orientation for solid kind {solid.kind}')
        label = names[solid.body]
        if label in bounds or len(solid.prisms) != 1:
            return {}
        prism = solid.prisms[0]
        polygons = list(prism.region.each())
        if len(polygons) != 1 or not polygons[0].is_box():
            return {}
        box = polygons[0].bbox()
        scale = float(solids.grid_um)
        bounds[label] = ((box.left*scale, box.bottom*scale, prism.zlow*scale),
                         (box.right*scale, box.top*scale, prism.zhigh*scale))
    return bounds


def center(bounds: Bounds) -> Coordinates:
    return tuple(a + (b-a)/2 for a, b in zip(*bounds))


def expanded_bounds(bounds: Bounds, request: EnclosingSurfaceOptions) -> Bounds:
    lower, upper = bounds
    lateral = request.lateral_clearance_um
    result = ((lower[0]-lateral, lower[1]-lateral, lower[2]-request.below_clearance_um),
              (upper[0]+lateral, upper[1]+lateral, upper[2]+request.above_clearance_um))
    if any(not math.isfinite(value) for point in result for value in point) or any(
            not (a < lo < hi < b) for a, lo, hi, b in zip(result[0], lower, upper, result[1])):
        raise FieldSolverError('Enclosing clearances must produce finite, strictly expanded bounds')
    return result


def enclosing_bounds(bounds: Dict[str, Bounds], requests: Sequence[EnclosingSurfaceOptions]) -> Dict[str, Bounds]:
    if not requests:
        return {}
    if not bounds:
        raise FieldSolverError('Enclosing surfaces require single rectangular prisms for every terminal')
    result = {}
    for request in requests:
        if request.conductor_id in result:
            raise FieldSolverError('Enclosing surfaces repeat a conductor_id')
        if request.conductor_id not in bounds:
            raise FieldSolverError(f"Unknown enclosing-surface conductor '{request.conductor_id}'; valid values: {', '.join(bounds)}")
        lower, upper = expanded_bounds(bounds[request.conductor_id], request)
        for name, (other_lower, other_upper) in bounds.items():
            if name != request.conductor_id and all(a <= d and c <= b for a, b, c, d in
                                                   zip(lower, upper, other_lower, other_upper)):
                raise FieldSolverError(f"Enclosing surface for '{request.conductor_id}' contains or touches conductor '{name}'")
        for name, (other_lower, other_upper) in result.items():
            if all(a <= d and c <= b for a, b, c, d in zip(lower, upper, other_lower, other_upper)):
                raise FieldSolverError(f"Enclosing surfaces for '{request.conductor_id}' and '{name}' overlap or touch")
        result[request.conductor_id] = (lower, upper)
    return result


def partition_requests(bounds: Dict[str, Bounds], requests: Sequence[EnclosingSurfaceOptions]) -> List['BoxPartition']:
    boxes = enclosing_bounds(bounds, requests)
    if not boxes:
        return []
    from klayout_pex_plugins.gmsh import BoxPartition
    return [BoxPartition(f'palace_charge_surface_{i}', lower, upper)
            for i, (lower, upper) in enumerate(boxes.values())]


def point(coordinates: Coordinates) -> CalibrationInput.PointUm:
    return CalibrationInput.PointUm(x=coordinates[0], y=coordinates[1], z=coordinates[2])


def coordinates(value: CalibrationInput.PointUm) -> Coordinates:
    return value.x, value.y, value.z


def record_surfaces(metadata: CalibrationInput, mesh: 'MeshResult', bounds: Dict[str, Bounds],
                    requests: Sequence[EnclosingSurfaceOptions], partitions: Sequence['BoxPartition']):
    metadata.surface_charge = bool(bounds) and set(bounds) == {group.name for group in mesh.terminals}
    if not metadata.surface_charge:
        if requests:
            raise FieldSolverError('Enclosing surfaces require verified bounds for every meshed terminal')
        return
    selected = {request.conductor_id: (partition, group) for request, partition, group in
                zip(requests, partitions, mesh.internal_surfaces)}
    if (len(selected) != len(requests) or len(mesh.internal_surfaces) != len(requests)
            or any(partition.name != group.name for partition, group in zip(partitions, mesh.internal_surfaces))):
        raise FieldSolverError('Mesher did not return every requested enclosing surface')
    next_index = max([group.tag for group in mesh.terminals] + [group.tag for group in mesh.internal_surfaces]) + 1
    for terminal in metadata.terminals:
        box = bounds[terminal.conductor_id]
        terminal.lower_bound.CopyFrom(point(box[0]))
        terminal.upper_bound.CopyFrom(point(box[1]))
        direct = CalibrationInput.FluxSurface(index=terminal.index, terminal_index=terminal.index,
            boundary_attribute=terminal.index, orientation_center=point(center(box)))
        surface = metadata.flux_surfaces.add()
        surface.CopyFrom(direct)
        if terminal.conductor_id in selected:
            partition, group = selected[terminal.conductor_id]
            surface.boundary_attribute = group.tag
            surface.lower_bound.CopyFrom(point(partition.lower_um))
            surface.upper_bound.CopyFrom(point(partition.upper_um))
            direct.index = next_index
            next_index += 1
        if requests:
            metadata.direct_flux_surfaces.add().CopyFrom(direct)


def flux_configuration(metadata: CalibrationInput) -> List[Dict[str, Any]]:
    """Validate the typed receipt, then express the external Palace JSON contract."""
    terminals = {terminal.index: terminal for terminal in metadata.terminals}
    if len(terminals) != len(metadata.terminals) or any(tag <= 0 for tag in terminals):
        raise FieldSolverError('Palace input repeats or omits a terminal index')
    if len({t.conductor_id for t in terminals.values()}) != len(terminals) or any(not t.conductor_id for t in terminals.values()):
        raise FieldSolverError('Palace terminal identities must be unique and nonempty')
    requests = {item.conductor_id: EnclosingSurfaceOptions(item.conductor_id, item.lateral_clearance_um,
                    item.below_clearance_um, item.above_clearance_um) for item in metadata.controls.enclosing_surfaces}
    if len(requests) != len(metadata.controls.enclosing_surfaces):
        raise FieldSolverError('Enclosing surfaces repeat a conductor_id')
    if not metadata.surface_charge:
        if metadata.flux_surfaces or metadata.direct_flux_surfaces or requests:
            raise FieldSolverError('Palace surface-charge declaration contradicts its recorded surfaces')
        return []
    if not set(requests).issubset({t.conductor_id for t in terminals.values()}):
        raise FieldSolverError('Enclosing surface names an unknown terminal')
    bounds = {}
    for tag, terminal in terminals.items():
        if not terminal.HasField('lower_bound') or not terminal.HasField('upper_bound'):
            raise FieldSolverError('Palace surface charge needs recorded rectangular terminal bounds')
        box = coordinates(terminal.lower_bound), coordinates(terminal.upper_bound)
        if (any(not math.isfinite(v) for p in box for v in p)
                or any(a >= b or not math.isfinite(b - a) for a, b in zip(*box))):
            raise FieldSolverError('Palace terminal bounds must be finite and strictly ordered')
        bounds[tag] = box
    enclosing = enclosing_bounds({terminals[tag].conductor_id: box for tag, box in bounds.items()}, tuple(requests.values()))
    if len(metadata.flux_surfaces) != len(terminals) or {s.terminal_index for s in metadata.flux_surfaces} != set(terminals):
        raise FieldSolverError('Palace needs exactly one selected surface per terminal')
    if requests and (len(metadata.direct_flux_surfaces) != len(terminals)
                     or {s.terminal_index for s in metadata.direct_flux_surfaces} != set(terminals)):
        raise FieldSolverError('Enclosing-surface evidence needs complete direct-surface diagnostics')
    if not requests and metadata.direct_flux_surfaces:
        raise FieldSolverError('Unexpected additional direct-surface diagnostics')
    selected = {s.terminal_index: s for s in metadata.flux_surfaces}
    if len({s.boundary_attribute for s in selected.values()}) != len(selected):
        raise FieldSolverError('Selected charge surfaces must have distinct boundary attributes')
    configuration = {}
    for direct, surfaces in ((False, metadata.flux_surfaces), (True, metadata.direct_flux_surfaces)):
        for surface in surfaces:
            tag = surface.terminal_index
            name = terminals[tag].conductor_id
            request = None if direct else requests.get(name)
            if surface.index <= 0 or surface.boundary_attribute <= 0 or coordinates(surface.orientation_center) != center(bounds[tag]):
                raise FieldSolverError('Palace surface needs valid indices and its exact outward-orientation center')
            if not direct and surface.index != tag:
                raise FieldSolverError('Selected flux index must match its terminal index')
            if request is not None:
                expected = enclosing[name]
                if (not surface.HasField('lower_bound') or not surface.HasField('upper_bound')
                        or (coordinates(surface.lower_bound), coordinates(surface.upper_bound)) != expected
                        or surface.boundary_attribute in terminals):
                    raise FieldSolverError('Enclosing-surface geometry differs from its declared clearances')
            elif surface.HasField('lower_bound') or surface.HasField('upper_bound') or surface.boundary_attribute != tag:
                raise FieldSolverError('Direct flux must use its conductor boundary')
            if direct and name not in requests and surface != selected[tag]:
                raise FieldSolverError('Unchanged direct surface differs from its selected measurement')
            value = {'Index': surface.index, 'Attributes': [surface.boundary_attribute], 'Type': 'Electric',
                     'Center': list(coordinates(surface.orientation_center))}
            if surface.index in configuration and (not direct or name in requests or configuration[surface.index] != value):
                raise FieldSolverError('Palace flux indices must uniquely identify their measurements')
            configuration[surface.index] = value
    return list(configuration.values())

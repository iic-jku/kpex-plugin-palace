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

"""Validated Palace calibration controls and protobuf serialization."""

from dataclasses import dataclass
import math
from typing import Optional, Tuple

from google.protobuf.any_pb2 import Any
from google.protobuf.message import DecodeError

from kpex.plugin_api.v1.calibration import CalibrationError, SolveOptions
from kpex_protobuf.kpex.calibration.solving_pb2 import CalibrationSolveOptions
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import ElectrostaticBoundaryConditions as Boundary
from .protobuf.calibration_pb2 import CalibrationControls, EnclosingSurface
from .solver_controls import DEFAULT_ERROR_ESTIMATOR_TOLERANCE, validate_error_estimator_tolerance


@dataclass(frozen=True)
class EnclosingSurfaceOptions:
    conductor_id: str
    lateral_clearance_um: float
    below_clearance_um: float
    above_clearance_um: float

    def __post_init__(self):
        if not isinstance(self.conductor_id, str) or not self.conductor_id:
            raise CalibrationError('Enclosing surface needs a conductor_id')
        for name in ('lateral_clearance_um', 'below_clearance_um', 'above_clearance_um'):
            value = getattr(self, name)
            try:
                valid = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0
            except OverflowError:
                valid = False
            if not valid:
                raise CalibrationError(f'Enclosing surface {name} must be finite and positive')


@dataclass(frozen=True)
class PalaceSolveOptions(SolveOptions):
    mesh_size_edge_um: float = 1.0
    mesh_size_max_um: float = 4.0
    mesh_scale: float = 1.0
    polynomial_order: int = 1
    outer_boundary: int = Boundary.ZERO_NORMAL_FLUX
    linear_solver_tolerance: float = 1e-8
    linear_solver_max_iterations: int = 200
    error_estimator_tolerance: Optional[float] = DEFAULT_ERROR_ESTIMATOR_TOLERANCE
    enclosing_surfaces: Tuple[EnclosingSurfaceOptions, ...] = ()
    exterior_padding_um: float = 0.0

    def __post_init__(self):
        super().__post_init__()
        try:
            validate_error_estimator_tolerance(self.error_estimator_tolerance)
        except ValueError as exc:
            raise CalibrationError(str(exc)) from exc
        if not isinstance(self.enclosing_surfaces, tuple) or any(
                not isinstance(item, EnclosingSurfaceOptions) for item in self.enclosing_surfaces):
            raise CalibrationError('enclosing_surfaces must be a tuple of EnclosingSurfaceOptions')
        if len({item.conductor_id for item in self.enclosing_surfaces}) != len(self.enclosing_surfaces):
            raise CalibrationError('Enclosing surfaces repeat a conductor_id')
        for name in ('mesh_size_edge_um', 'mesh_size_max_um', 'mesh_scale', 'linear_solver_tolerance'):
            value = getattr(self, name)
            try:
                valid = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0
            except OverflowError:
                valid = False
            if not valid:
                raise CalibrationError(f'{name} must be finite and positive')
        value = self.exterior_padding_um
        try:
            valid = not isinstance(value, bool) and isinstance(value, (int, float)) \
                    and math.isfinite(value) and value >= 0
        except OverflowError:
            valid = False
        if not valid:
            raise CalibrationError('exterior_padding_um must be finite and nonnegative')
        if self.linear_solver_tolerance >= 1:
            raise CalibrationError('linear_solver_tolerance must be less than 1')
        if self.mesh_size_max_um < self.mesh_size_edge_um:
            raise CalibrationError('mesh_size_max_um must be at least mesh_size_edge_um')
        for size in (self.mesh_size_edge_um, self.mesh_size_max_um):
            if not math.isfinite(size * self.mesh_scale) or size * self.mesh_scale <= 0:
                raise CalibrationError('Scaled mesh lengths must be finite and positive')
        for name in ('polynomial_order', 'linear_solver_max_iterations'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 2**31 - 1:
                raise CalibrationError(f'{name} must be a positive signed 32-bit integer')
        if isinstance(self.outer_boundary, bool) or not isinstance(self.outer_boundary, int) or self.outer_boundary not in (Boundary.GROUND, Boundary.ZERO_NORMAL_FLUX):
            raise CalibrationError('outer_boundary must be GROUND or ZERO_NORMAL_FLUX')


def controls_message(payload: Any) -> CalibrationControls:
    controls = CalibrationControls()
    try:
        if not payload.Unpack(controls):
            raise CalibrationError('Palace requires kpex.palace.CalibrationControls')
    except DecodeError as exc:
        raise CalibrationError('Invalid Palace controls payload') from exc
    return controls


def options_message(options: PalaceSolveOptions) -> CalibrationSolveOptions:
    if not isinstance(options, PalaceSolveOptions):
        raise CalibrationError('Palace requires PalaceSolveOptions')
    controls = CalibrationControls(**{field.name: getattr(options, field.name)
                                     for field in CalibrationControls.DESCRIPTOR.fields
                                     if field.name != 'enclosing_surfaces' and getattr(options, field.name) is not None})
    controls.enclosing_surfaces.extend(EnclosingSurface(**{
        field.name: getattr(surface, field.name) for field in EnclosingSurface.DESCRIPTOR.fields})
        for surface in options.enclosing_surfaces)
    result = CalibrationSolveOptions(jobs=options.jobs, threads_per_job=options.threads_per_job,
                                    solver_timeout_seconds=options.solver_timeout_seconds)
    result.solver_controls.Pack(controls)
    return result


def options_from_message(message: CalibrationSolveOptions) -> PalaceSolveOptions:
    controls = controls_message(message.solver_controls)
    return PalaceSolveOptions(jobs=message.jobs, threads_per_job=message.threads_per_job,
                              solver_timeout_seconds=message.solver_timeout_seconds,
                              error_estimator_tolerance=(controls.error_estimator_tolerance
                                  if controls.HasField('error_estimator_tolerance') else None),
                              enclosing_surfaces=tuple(EnclosingSurfaceOptions(**{
                                  field.name: getattr(surface, field.name) for field in EnclosingSurface.DESCRIPTOR.fields})
                                  for surface in controls.enclosing_surfaces),
                              **{field.name: getattr(controls, field.name) for field in controls.DESCRIPTOR.fields
                                 if field.name not in ('enclosing_surfaces', 'error_estimator_tolerance')})

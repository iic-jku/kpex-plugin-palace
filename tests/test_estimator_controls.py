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

"""Estimator controls must not change the potential solve or enable adaptation."""

import math
from types import SimpleNamespace
from typing import Optional

import pytest

from kpex.plugin_api.v1.field_solver import FieldSolverError
from klayout_pex_plugins.palace.exporter import PalaceExporterOptions, palace_config
from klayout_pex_plugins.palace.options import (
    PalaceSolveOptions, controls_message, options_from_message, options_message,
)


@pytest.mark.parametrize('value', [None, math.nextafter(0, 1), 1e-6, 1e-2, math.nextafter(1, 0)])
def test_estimator_values_and_presence_roundtrip(value: Optional[float]):
    # Absence delegates to the solver; explicit zero cannot be mistaken for absence.
    options = PalaceSolveOptions(error_estimator_tolerance=value)
    message = options_message(options)
    controls = controls_message(message.solver_controls)
    assert controls.HasField('error_estimator_tolerance') == (value is not None)
    assert options_from_message(message) == options
    settings = PalaceExporterOptions(error_estimator_tolerance=value)
    mesh = SimpleNamespace(terminals=(), dielectrics=(), outer_boundary=None, msh_path='mesh.msh')
    config = palace_config(mesh, settings)
    linear = config['Solver']['Linear']
    assert ('EstimatorTol' in linear) == (value is not None)
    if value is not None:
        assert linear['EstimatorTol'] == value
    assert linear['Tol'] == 1e-8
    assert linear['MaxIts'] == 200
    assert config['Model']['Refinement']['MaxIts'] == 0


@pytest.mark.parametrize('value', [0, -math.nextafter(0, 1), -1, 1, math.nextafter(1, 2),
                                 float('nan'), float('inf'), -float('inf'), True, False, '0.01', 10**400])
def test_invalid_estimator_tolerance_is_rejected_before_meshing(value):
    with pytest.raises(FieldSolverError, match='error_estimator_tolerance'):
        PalaceSolveOptions(error_estimator_tolerance=value)
    with pytest.raises((ValueError, TypeError), match='error_estimator_tolerance'):
        PalaceExporterOptions(error_estimator_tolerance=value)


def test_new_defaults_record_fixed_mesh_estimator_tolerance():
    options = PalaceSolveOptions()
    assert options.error_estimator_tolerance == 1e-2
    assert controls_message(options_message(options).solver_controls).error_estimator_tolerance == 1e-2
    assert PalaceExporterOptions().error_estimator_tolerance == 1e-2


def test_explicit_zero_in_protobuf_is_not_solver_default():
    message = options_message(PalaceSolveOptions())
    controls = controls_message(message.solver_controls)
    controls.error_estimator_tolerance = 0
    message.solver_controls.Pack(controls)
    with pytest.raises(FieldSolverError, match='error_estimator_tolerance'):
        options_from_message(message)

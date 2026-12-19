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

"""Typed clearances reject invalid values before any geometry work."""

from dataclasses import replace
from typing import Any

import pytest

from kpex.plugin_api.v1.field_solver import FieldSolverError
from klayout_pex_plugins.palace.options import (
    EnclosingSurfaceOptions, PalaceSolveOptions, options_message, options_from_message,
)


@pytest.mark.parametrize('name', ['lateral_clearance_um', 'below_clearance_um', 'above_clearance_um'])
@pytest.mark.parametrize('value', [0, -1e-12, float('nan'), float('inf'), True, '0.1', 10**400])
def test_invalid_clearance_is_rejected_without_meshing(name: str, value: Any):
    with pytest.raises(FieldSolverError, match='finite and positive'):
        replace(EnclosingSurfaceOptions('A', .1, .1, .1), **{name: value})


def test_enclosing_options_roundtrip_and_duplicate_names():
    surface = EnclosingSurfaceOptions('A', .5, .5, .1)
    options = PalaceSolveOptions(enclosing_surfaces=(surface,))
    assert options_from_message(options_message(options)) == options
    with pytest.raises(FieldSolverError, match='repeat'):
        PalaceSolveOptions(enclosing_surfaces=(surface, surface))
    with pytest.raises(FieldSolverError, match='conductor_id'):
        replace(surface, conductor_id='')


@pytest.mark.parametrize('padding', [0, 1e-12, .5, 16])
def test_exterior_padding_has_typed_roundtrip(padding: float):
    options = PalaceSolveOptions(exterior_padding_um=padding)
    assert options_from_message(options_message(options)) == options


@pytest.mark.parametrize('padding', [-1e-12, float('nan'), float('inf'), True, '1', 10**400])
def test_invalid_exterior_padding_is_rejected_without_meshing(padding: Any):
    with pytest.raises(FieldSolverError, match='exterior_padding_um'):
        PalaceSolveOptions(exterior_padding_um=padding)

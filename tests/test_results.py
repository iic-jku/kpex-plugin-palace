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

"""Native CSV boundary tests use independent, deliberately asymmetric evidence."""

from pathlib import Path

import pytest

from klayout_pex_plugins.palace.results import PalaceResultError, read_matrix
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import ElectrostaticBoundaryConditions as Boundary


from .native_reports import reports

def test_energy_mapping_keeps_terminal_order(tmp_path: Path):
    energy, _, _ = reports(tmp_path)
    # The requested identities are a set; the native order is the terminal order.
    native = read_matrix(energy, {2: 'A', 5: 'B', 9: 'subs'}, ['subs', 'B', 'A'], Boundary.GROUND)
    assert list(native.conductor_ids) == ['A', 'B', 'subs']
    assert list(native.native_labels) == ['2', '5', '9']
    assert [list(row.values) for row in native.rows] == [[3e-15, -2e-15, -1e-15], [-2e-15, 5e-15, -3e-15], [-1e-15, -3e-15, 4e-15]]
    assert native.conductor_selection == native.ALL_CONDUCTORS
    assert native.boundary_conditions.outer_boundary == Boundary.GROUND


def test_charge_voltage_normalization_preserves_reciprocity_error(tmp_path: Path):
    _, flux, voltage = reports(tmp_path)
    native = read_matrix(flux, {2: 'A', 5: 'B', 9: 'subs'}, ['A', 'B', 'subs'],
                         Boundary.ZERO_NORMAL_FLUX, excitation_path=voltage)
    expected = [[3.1e-15, -2e-15, -1.2e-15], [-2e-15, 5e-15, -3e-15], [-1.1e-15, -3e-15, 4.2e-15]]
    for row, values in zip(native.rows, expected, strict=True):
        assert list(row.values) == pytest.approx(values, rel=1e-14, abs=0)
    assert not native.HasField('source_value_scale_to_farads')


@pytest.mark.parametrize('before, after', [
    ('(F)', '(pF)'), ('C[i][9]', 'C[i][2]'), ('9,4e-15', '2,4e-15'),
    ('9,4e-15', '9.5,4e-15'), ('9,4e-15', 'nan,4e-15'),
    ('3e-15', 'nan'), ('3e-15', 'inf'), ('5,-3e-15,-2e-15,5e-15', '5,-3e-15,-2e-15'),
    ('9,4e-15,-1e-15,-3e-15\n', ''),
])
def test_malformed_native_output_rejected(tmp_path: Path, before: str, after: str):
    energy, _, _ = reports(tmp_path)
    energy.write_text(energy.read_text(encoding='utf-8').replace(before, after), encoding='utf-8')
    with pytest.raises(PalaceResultError):
        read_matrix(energy, {2: 'A', 5: 'B', 9: 'subs'}, ['A', 'B', 'subs'], Boundary.GROUND)


@pytest.mark.parametrize('value', ['0', 'nan', 'inf', '1e-320'])
def test_invalid_excitation_and_overflow_rejected(tmp_path: Path, value: str):
    _, flux, voltage = reports(tmp_path)
    voltage.write_text(voltage.read_text(encoding='utf-8').replace('2,2', '2,' + value), encoding='utf-8')
    # A subnormal voltage can overflow the conversion even though the input is finite.
    if value == '1e-320':
        flux.write_text(flux.read_text(encoding='utf-8').replace('6.2e-15', '1'), encoding='utf-8')
    with pytest.raises(PalaceResultError):
        read_matrix(flux, {2: 'A', 5: 'B', 9: 'subs'}, ['A', 'B', 'subs'], Boundary.GROUND, excitation_path=voltage)


# Identities: repeated terminal, repeated, missing and unknown requested conductor.
@pytest.mark.parametrize('terminals,conductor_ids,boundary', [
    ({2: 'A', 5: 'A', 9: 'subs'}, ['A', 'subs'], Boundary.GROUND),
    ({2: 'A', 5: 'B', 9: 'subs'}, ['A', 'A', 'B', 'subs'], Boundary.GROUND),
    ({2: 'A', 5: 'B', 9: 'subs'}, ['A', 'B'], Boundary.GROUND),
    ({2: 'A', 5: 'B', 9: 'subs'}, ['A', 'B', 'subs', 'C'], Boundary.GROUND),
    ({2: 'A', 5: 'B', 9: 'subs'}, ['A', 'B', 'subs'], Boundary.OPEN_DOMAIN),
    ({2: 'A', 5: 'B', 9: 'subs'}, ['A', 'B', 'subs'], 0),
])
def test_invalid_mapping_or_boundary_rejected(tmp_path: Path, terminals, conductor_ids, boundary: int):
    energy, _, _ = reports(tmp_path)
    with pytest.raises(PalaceResultError):
        read_matrix(energy, terminals, conductor_ids, boundary)

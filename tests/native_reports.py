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

"""Independent, cheap native Palace evidence for collection tests."""

from pathlib import Path

def reports(tmp_path: Path):
    # Both axes are permuted independently, and excitation voltages are not 1 V.
    # Symmetric inputs would hide a transpose; equal voltages would hide wrong-axis scaling.
    energy = tmp_path / 'terminal-C.csv'
    energy.write_text('i, C[i][9] (F), C[i][2] (F), C[i][5] (F)\n'
                      '5,-3e-15,-2e-15,5e-15\n2,-1e-15,3e-15,-2e-15\n9,4e-15,-1e-15,-3e-15\n', encoding='utf-8')
    flux = tmp_path / 'surface-F.csv'
    flux.write_text('i, Φ_elec[9] (C), Φ_elec[2] (C), Φ_elec[5] (C)\n'
                    '5,-12e-15,-8e-15,20e-15\n2,-2.2e-15,6.2e-15,-4e-15\n9,12.6e-15,-3.6e-15,-9e-15\n', encoding='utf-8')
    voltage = tmp_path / 'terminal-V.csv'
    voltage.write_text('i, V_inc[i] (V)\n2,2\n9,3\n5,4\n', encoding='utf-8')
    return energy, flux, voltage

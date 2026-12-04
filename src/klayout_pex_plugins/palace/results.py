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

"""Read Palace's native electrostatic CSVs without meshing or running a solver.

Palace's electrostatic driver writes terminal-C from field energy and copies its
upper triangle to the lower triangle. Surface flux is separate directed charge
information. See palace/drivers/electrostaticsolver.cpp and the Palace boundary
postprocessing guide. Do not infer reciprocity from the energy matrix's symmetry.
"""

import csv
import math
from pathlib import Path
import re
from typing import Dict, List, Mapping, Optional, Tuple, AbstractSet

from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import (
    ElectrostaticBoundaryConditions as Boundary, MaxwellCapacitanceMatrix as Matrix,
)


class PalaceResultError(ValueError):
    """Native evidence is incomplete, ambiguous or inconsistent with the deck."""


def _csv(path: Path, column_pattern: str) -> Tuple[List[int], Dict[int, List[float]]]:
    try:
        with path.open(encoding='utf-8', newline='') as stream:
            reader = csv.reader(stream, skipinitialspace=True, strict=True)
            header = next(reader, [])
            if len(header) < 2 or header[0].strip() != 'i':
                raise PalaceResultError(f"Expected excitation index column in '{path}'")
            columns = []
            for label in header[1:]:
                match = re.fullmatch(column_pattern, label.strip())
                if match is None:
                    raise PalaceResultError(f"Unexpected column or units {label!r} in '{path}'")
                columns.append(int(match[1]) if match.groups() else 0)
            if len(set(columns)) != len(columns):
                raise PalaceResultError(f"Duplicate measurement column in '{path}'")
            rows = {}
            for row in reader:
                if len(row) != len(header):
                    raise PalaceResultError(f"Incomplete row in '{path}'")
                index = float(row[0])
                values = [float(value) for value in row[1:]]
                if not math.isfinite(index) or not index.is_integer() or index <= 0 or int(index) in rows:
                    raise PalaceResultError(f"Invalid or duplicate excitation index in '{path}'")
                if not all(math.isfinite(value) for value in values):
                    raise PalaceResultError(f"Nonfinite measurement in '{path}'")
                rows[int(index)] = values
            return columns, rows
    except PalaceResultError:
        raise
    except (OSError, UnicodeError, ValueError, csv.Error) as exc:
        raise PalaceResultError(f"Cannot read Palace results '{path}': {exc}") from exc


def read_matrix(path: Path, terminals: Mapping[int, str], signals: List[str], ground: str,
                outer_boundary: int, *, excitation_path: Optional[Path] = None,
                flux_indices: Optional[Mapping[int, int]] = None,
                declared_flux_indices: Optional[AbstractSet[int]] = None) -> Tuple[Matrix, Matrix]:
    """Return native and grounded matrices with charge rows in declared terminal order.

    Without excitation_path, read terminal-C.csv in farads (field energy).
    With it, read surface-F.csv in coulombs and divide each excitation by its
    recorded terminal-V.csv voltage. The deck must orient each flux surface
    outward from its conductor. flux_indices maps terminal tags to selected
    measurements; declared_flux_indices includes retained direct diagnostics.
    Every declared column must be present and finite, including unselected ones.
    No sign repair, symmetrization or clipping occurs.
    """
    if (not terminals or any(isinstance(tag, bool) or not isinstance(tag, int) or tag <= 0 for tag in terminals)
            or any(not isinstance(name, str) or not name for name in terminals.values())
            or len(set(terminals.values())) != len(terminals)):
        raise PalaceResultError('Terminal tags and conductor identities must be unique and nonempty')
    if (not signals or any(not name for name in signals) or len(set(signals)) != len(signals)
            or not ground or ground in signals or set(terminals.values()) != {*signals, ground}):
        raise PalaceResultError('Terminal mapping must identify exactly the measured conductors and finite ground')
    if outer_boundary not in (Boundary.GROUND, Boundary.ZERO_NORMAL_FLUX):
        raise PalaceResultError('Palace requires an explicit finite-domain boundary condition')
    pattern = r'C\[i\]\[(\d+)\] \(F\)' if excitation_path is None else r'Φ_elec\[(\d+)\] \(C\)'
    columns, rows = _csv(path, pattern)
    tags = set(terminals)
    selected = dict(flux_indices) if flux_indices is not None else {tag: tag for tag in tags}
    declared = set(declared_flux_indices) if declared_flux_indices is not None else tags
    if excitation_path is None and (flux_indices is not None or declared_flux_indices is not None):
        raise PalaceResultError('Flux selection requires electric-flux evidence and excitation voltages')
    if (set(selected) != tags or len(set(selected.values())) != len(tags)
            or not set(selected.values()).issubset(declared)
            or any(isinstance(tag, bool) or not isinstance(tag, int) or tag <= 0
                   for tag in (*declared, *selected, *selected.values()))):
        raise PalaceResultError('Invalid selected or declared flux indices')
    if set(columns) != declared or set(rows) != tags:
        raise PalaceResultError('Native matrix does not contain exactly the declared terminals and excitations')
    voltages = {tag: 1.0 for tag in tags}
    if excitation_path is not None:
        voltage_columns, voltage_rows = _csv(excitation_path, r'V_inc\[i\] \(V\)')
        if voltage_columns != [0] or set(voltage_rows) != tags:
            raise PalaceResultError('Incomplete Palace excitation voltages')
        voltages = {tag: values[0] for tag, values in voltage_rows.items()}
        if any(value == 0 for value in voltages.values()):
            raise PalaceResultError('Palace excitation voltages must be nonzero')
    # Native rows enumerate excitations, whereas portable charge rows enumerate
    # measured conductors. Explicit tags handle arbitrary row/column permutations.
    order = list(terminals)
    native = Matrix(unit=Matrix.FARAD, conductor_ids=[terminals[tag] for tag in order],
                    native_labels=[str(tag) for tag in order], conductor_selection=Matrix.ALL_CONDUCTORS,
                    index_convention=Matrix.CHARGE_ROWS)
    native.boundary_conditions.outer_boundary = outer_boundary
    if excitation_path is None:
        native.source_value_scale_to_farads = 1.0
    for charge in order:
        column = columns.index(selected[charge])
        values = [rows[excitation][column] / voltages[excitation] for excitation in order]
        if not all(math.isfinite(value) for value in values):
            raise PalaceResultError('Charge divided by excitation voltage is not finite')
        native.rows.add(values=values)
    measured = Matrix(unit=Matrix.FARAD, conductor_ids=signals,
                      conductor_selection=Matrix.GROUNDED_PRINCIPAL_SUBMATRIX,
                      grounded_conductor_ids=[ground], index_convention=Matrix.CHARGE_ROWS)
    measured.boundary_conditions.CopyFrom(native.boundary_conditions)
    positions = [list(native.conductor_ids).index(name) for name in signals]
    for i in positions:
        measured.rows.add(values=[native.rows[i].values[j] for j in positions])
    return native, measured

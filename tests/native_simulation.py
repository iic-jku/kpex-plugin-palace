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

"""Shared native execution and verified collection for simulation tests."""

from pathlib import Path
import subprocess

from kpex.plugin_api.v1.calibration_artifacts import artifact_reference
from kpex_protobuf.kpex.calibration.preparation_pb2 import CalibrationCase
from kpex_protobuf.kpex.calibration.solving_pb2 import (
    CalibrationCaseResult, CalibrationRunCase, CalibrationRunCheckpoint,
)
from kpex_protobuf.kpex.result.solver_execution_pb2 import SolverIdentity
from klayout_pex_plugins.palace.calibration import PalaceCalibrationBackend
from klayout_pex_plugins.palace.options import PalaceSolveOptions


def solve_and_collect(root: Path, case: CalibrationRunCase, options: PalaceSolveOptions,
                       backend: PalaceCalibrationBackend, solver: SolverIdentity) -> CalibrationCaseResult:
    primary = root / case.primary_input_path
    log = root / case.log_path
    with log.open('w', encoding='utf-8') as stream:
        result = subprocess.run(backend.execution_arguments(case, solver, root, options),
                                cwd=primary.parent, stdout=stream, stderr=subprocess.STDOUT, timeout=180)
    assert result.returncode == 0, log.read_text(encoding='utf-8')
    checkpoint = CalibrationRunCheckpoint(case_id=case.case_id, log=artifact_reference(log, root))
    for output in case.outputs:
        path = root / output.path
        if path.is_file():
            checkpoint.outputs.add(artifact=artifact_reference(path, root), role=output.role)
    pattern = CalibrationCase(id=case.case_id)
    pattern.measurement.conductor_order.extend(['A', 'B'])
    pattern.measurement.reference.profile = 'subs'
    record = CalibrationCaseResult(case_id=case.case_id)
    backend.collect_result(case, checkpoint, pattern, root, solver.version, record)
    assert record.status == CalibrationCaseResult.COLLECTED, record.diagnostics
    backend.verify_result(case, checkpoint, pattern, root, record, solver.version)
    return record

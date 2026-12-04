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

"""Executable identity must name the numerical binary, never only its launcher."""

from pathlib import Path
import shlex
import subprocess

import pytest

from kpex.plugin_api.v1.calibration import CalibrationError
from kpex.plugin_api.v1.calibration_artifacts import sha256_file
from klayout_pex_plugins.palace import execution


def test_missing_executable_is_reported_before_preparation(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(execution.shutil, 'which', lambda path: None)
    with pytest.raises(CalibrationError, match='not found'):
        execution.solver_identity('missing-palace')


def test_launcher_records_actual_binary_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    launcher = tmp_path / 'launcher'
    launcher.write_bytes(b'#!/bin/sh\n')
    binary = tmp_path / 'native palace'
    binary.write_bytes(b'native executable bytes')
    calls = []
    def version(path: Path, *, launcher: bool) -> str:
        calls.append((path, launcher))
        if launcher:
            return f'>> {shlex.quote(str(binary))} --version\n'
        return 'Palace version: v0.19.0-541-gbe4b5d36\n'
    monkeypatch.setattr(execution.shutil, 'which', lambda path: str(launcher) if path == 'palace' else str(binary))
    monkeypatch.setattr(execution, '_version', version)
    identity = execution.solver_identity('palace')
    assert identity.executable_path == str(binary.resolve())
    assert identity.executable_sha256 == sha256_file(binary)
    assert identity.version == 'v0.19.0-541-gbe4b5d36'
    assert calls == [(launcher.resolve(), True), (binary.resolve(), False)]


@pytest.mark.parametrize('defect', ['ambiguous-version', 'changed-binary', 'ambiguous-launcher'])
def test_unverifiable_binary_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, defect: str):
    path = tmp_path / 'palace'
    path.write_bytes(b'#!/bin/sh\n' if defect == 'ambiguous-launcher' else b'native executable bytes')
    def version(*args, **kwargs) -> str:
        if defect == 'ambiguous-version':
            return 'Palace version: first\nPalace version: second\n'
        if defect == 'changed-binary':
            path.write_bytes(b'changed while identifying')
            return 'Palace version: first\n'
        return '>> first --version\n>> second --version\n'
    monkeypatch.setattr(execution.shutil, 'which', lambda value: str(path))
    monkeypatch.setattr(execution, '_version', version)
    with pytest.raises(CalibrationError, match='ambiguous|Cannot identify'):
        execution.solver_identity(str(path))


def test_version_probe_timeout_has_domain_error(monkeypatch: pytest.MonkeyPatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs['timeout'])
    monkeypatch.setattr(execution.subprocess, 'run', timeout)
    with pytest.raises(CalibrationError, match='Cannot identify') as error:
        execution._version(Path('palace'), launcher=False)
    assert isinstance(error.value.__cause__, subprocess.TimeoutExpired)


def test_concave_or_multilayer_body_omits_unverified_flux_orientation(two_nets):
    # The existing real scene contains a via joining two conductor prisms.
    # Its bounding-box center is not a generally valid outward-normal witness.
    from klayout_pex_plugins.palace.surfaces import rectangular_bounds
    assert rectangular_bounds(two_nets) == {}

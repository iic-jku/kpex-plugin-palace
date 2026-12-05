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

"""Shared validation for Palace's fixed-mesh error-estimation control."""

import math
from typing import Final, Optional

DEFAULT_ERROR_ESTIMATOR_TOLERANCE: Final[float] = 1e-2


def validate_error_estimator_tolerance(value: Optional[float]):
    """None delegates to Palace; an explicit relative tolerance lies in (0, 1)."""
    if value is None:
        return
    try:
        valid = (not isinstance(value, bool) and isinstance(value, (int, float))
                 and math.isfinite(value) and 0 < value < 1)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError('error_estimator_tolerance must be finite and between 0 and 1 (exclusive), or None')

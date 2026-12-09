"""Implementation of the ``dg_kit test`` command.

This module loads logical and physical models, applies configured
convention rules, and reports validation breaches.
"""

from __future__ import annotations

import logging
from typing import Any

from dg_kit.commands.common import validate_models


logger = logging.getLogger(__name__)


def run(
    config: dict[str, Any],
    convention_config: dict[str, Any],
) -> int:
    """Validate logical and physical model consistency against a convention.

    :param config: Project configuration with model locations and version info.
    :type config: dict[str, Any]
    :param convention_config: Convention settings and rule definitions.
    :type convention_config: dict[str, Any]
    :returns: Process-style exit status where ``0`` means success.
    :rtype: int
    """

    logger.info("Starting model validation according to convention...")

    _, _, passed = validate_models(config, convention_config)
    if not passed:
        return 1

    logger.info("Validation successful")
    return 0

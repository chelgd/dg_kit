"""Implementation of the ``dg_kit export`` command.

This module validates the configured version as ``dg_kit test`` does and, when
it passes, writes the selected sections in an export format.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from dg_kit.commands.common import validate_models
from dg_kit.export import DEFAULT_EXPORT_SCOPE, EXPORT_SCOPES
from dg_kit.export.formats import EXPORT_FORMATS
from dg_kit.export.snapshot import build_snapshot


logger = logging.getLogger(__name__)

DEFAULT_OUTPUT_STEM = "dg_kit_export"
STDOUT = "-"


def run(
    config: dict[str, Any],
    convention_config: dict[str, Any],
    export_format: str = "yaml",
    output: str | None = None,
    *,
    scope: str = DEFAULT_EXPORT_SCOPE,
) -> int:
    """Export the configured model version if it passes validation.

    Both models are always parsed and checked against the convention; ``scope``
    only selects the sections that are written. Nothing is written when
    validation reports an error.

    :param config: Project configuration with model locations and version info.
    :type config: dict[str, Any]
    :param convention_config: Convention settings and rule definitions.
    :type convention_config: dict[str, Any]
    :param export_format: Name of a format in :data:`dg_kit.export.formats.EXPORT_FORMATS`.
    :type export_format: str
    :param output: Output file path, ``"-"`` for stdout, or ``None`` for
        ``./dg_kit_export.<extension>``.
    :type output: str | None
    :param scope: Name of a scope in :data:`dg_kit.export.EXPORT_SCOPES`.
    :type scope: str
    :returns: Process-style exit status where ``0`` means success.
    :rtype: int
    """
    writer = EXPORT_FORMATS[export_format]
    sections = EXPORT_SCOPES[scope]
    version = config["version"]

    pm, odm_project, passed = validate_models(config, convention_config)
    if not passed:
        logger.error("Export aborted: the model does not pass validation.")
        return 1

    snapshot = build_snapshot(
        config["name"],
        version,
        pm if "physical_model" in sections else None,
        odm_project.get_model(version) if "logical_model" in sections else None,
        odm_project.get_bi(version) if "business_information" in sections else None,
    )

    if output == STDOUT:
        writer.write(snapshot, None)
        return 0

    destination = Path(output or f"{DEFAULT_OUTPUT_STEM}.{writer.extension}")
    writer.write(snapshot, destination)
    logger.info(f"Exported {config['name']} {version} to {destination}")

    return 0

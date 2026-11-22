"""Implementation of the ``dg_kit export`` command.

This module parses the physical model, the logical model and the business
information of the configured version and writes them in an export format.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from dg_kit.commands.common import parse_odm_project, parse_physical_model
from dg_kit.export.formats import EXPORT_FORMATS
from dg_kit.export.snapshot import build_snapshot


logger = logging.getLogger(__name__)

DEFAULT_OUTPUT_STEM = "dg_kit_export"
STDOUT = "-"


def run(
    config: dict[str, Any],
    export_format: str = "yaml",
    output: str | None = None,
) -> int:
    """Export the configured model version.

    :param config: Project configuration with model locations and version info.
    :type config: dict[str, Any]
    :param export_format: Name of a format in :data:`dg_kit.export.formats.EXPORT_FORMATS`.
    :type export_format: str
    :param output: Output file path, ``"-"`` for stdout, or ``None`` for
        ``./dg_kit_export.<extension>``.
    :type output: str | None
    :returns: Process-style exit status where ``0`` means success.
    :rtype: int
    """
    writer = EXPORT_FORMATS[export_format]
    version = config["version"]

    PM = parse_physical_model(config)
    odm_project = parse_odm_project(config, PM)

    for issue in odm_project.parsing_issues[version]:
        getattr(logger, issue.severity)(issue.message)

    snapshot = build_snapshot(
        config["name"],
        version,
        PM,
        odm_project.get_model(version),
        odm_project.get_bi(version),
    )

    if output == STDOUT:
        writer.write(snapshot, None)
        return 0

    destination = Path(output or f"{DEFAULT_OUTPUT_STEM}.{writer.extension}")
    writer.write(snapshot, destination)
    logger.info(f"Exported {config['name']} {version} to {destination}")

    return 0

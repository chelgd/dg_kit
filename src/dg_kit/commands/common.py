"""Helpers shared by ``dg_kit`` commands."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from dg_kit.base.convention import Convention, ConventionValidator
from dg_kit.base.enums import ConventionRuleSeverity
from dg_kit.base.physical_model import PhysicalModel
from dg_kit.integrations.dbt.parser import DBTParser
from dg_kit.integrations.odm.parser import ODMVersionedProjectParser


logger = logging.getLogger(__name__)


def parse_physical_model(config: dict[str, Any]) -> PhysicalModel:
    """Build the physical model described by the ``physical_model`` config section.

    Reads ``path`` and the optional ``source_paths``, ``ignore``,
    ``manifest_path`` and ``table_history`` keys. Relative paths are resolved from
    the current working directory.

    :param config: Project configuration with model locations and version info.
    :type config: dict[str, Any]
    :returns: Parsed physical model.
    :rtype: PhysicalModel
    :raises PhysicalModelError: When the dbt project cannot be resolved.
    """
    pm_config = config.get("physical_model", {})

    dbt_parser = DBTParser(
        Path(pm_config.get("path")),
        config["version"],
        source_paths=pm_config.get("source_paths"),
        ignore=pm_config.get("ignore"),
        manifest_path=pm_config.get("manifest_path"),
        table_history=pm_config.get("table_history"),
    )
    return dbt_parser.parse_pm()


def parse_odm_project(
    config: dict[str, Any], PM: PhysicalModel
) -> ODMVersionedProjectParser:
    """Parse the configured logical model version against a physical model.

    The returned parser holds the logical model (``get_model``), the business
    information (``get_bi``) and the parsing issues of ``config["version"]``.

    :param config: Project configuration with model locations and version info.
    :type config: dict[str, Any]
    :param PM: Physical model that ``pm_map`` references resolve against.
    :type PM: PhysicalModel
    :returns: ODM project parser with the configured version parsed.
    :rtype: ODMVersionedProjectParser
    """
    odm_project = ODMVersionedProjectParser(
        odm_project_path=Path(config.get("logical_model", {}).get("path"))
    )
    odm_project.parse_version(config["version"], PM)
    return odm_project


def validate_models(
    config: dict[str, Any], convention_config: dict[str, Any]
) -> tuple[PhysicalModel, ODMVersionedProjectParser, bool]:
    """Parse both models and check them against the convention.

    Logs every convention breach and logical model parsing issue at its
    severity.

    :param config: Project configuration with model locations and version info.
    :type config: dict[str, Any]
    :param convention_config: Convention settings and rule definitions.
    :type convention_config: dict[str, Any]
    :returns: The physical model, the ODM project parser, and whether no issue
        has ``error`` severity.
    :rtype: tuple[PhysicalModel, ODMVersionedProjectParser, bool]
    :raises PhysicalModelError: When the dbt project cannot be resolved.
    """
    PM = parse_physical_model(config)
    odm_project = parse_odm_project(config, PM)
    LM = odm_project.get_model(config["version"])

    convention = Convention(config["name"], convention_config)
    issues = ConventionValidator(LM, PM, convention).validate()
    issues += odm_project.parsing_issues[config["version"]]

    passed = True
    for issue in issues:
        getattr(logger, issue.severity)(issue.message)
        if issue.severity == ConventionRuleSeverity.ERROR:
            passed = False

    return PM, odm_project, passed

"""Implementation of the ``dg_kit sync`` command.

This module synchronizes the local logical model with the configured data
catalog backend.
"""

from __future__ import annotations

from typing import Any

from os import environ

from dg_kit.base.data_catalog import DataCatalog
from dg_kit.commands.common import parse_odm_project, parse_physical_model
from dg_kit.integrations.notion.api import NotionDataCatalog


def run(
    config: dict[str, Any],
) -> None:
    PM = parse_physical_model(config)

    odm_project = parse_odm_project(config, PM)
    LM = odm_project.get_model(config["version"])

    config["data_catalog"]["notion_token"] = environ["NOTION_TOKEN"]
    config["data_catalog"]["dc_table_id"] = environ["DATA_CATALOG_ID"]

    ndc_engine = NotionDataCatalog(
        notion_config=config["data_catalog"],
    )

    DC = DataCatalog(
        engine=ndc_engine,
        config=config,
    )

    DC.sync_with_model(LM)

    DC.save_to_local()

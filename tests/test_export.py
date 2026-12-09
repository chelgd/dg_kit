"""Tests for ``dg_kit export`` and the export snapshot."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

import dg_kit
from dg_kit.cli import main
from dg_kit.commands.common import parse_odm_project, parse_physical_model
from dg_kit.export.snapshot import EXPORT_SCHEMA_VERSION, build_snapshot

XML_HEADER = "<?xml version = '1.0' encoding = 'UTF-8'?>\n"

USER_DESCRIPTION = "Registered user.\nOne row per account."

CONVENTION = {
    "technical_fields": {},
    "lm_mapping_layers": ["core"],
    "rules": {
        "lm_x_pm_consistency": {
            "description": "Logical and physical models are consistent.",
            "severity": "error",
        },
        "allowed_dependencies": {
            "description": "Allowed layer dependencies.",
            "severity": "error",
            "rules": {"raw": ["app_export"], "core": ["raw"]},
        },
    },
}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_yaml(path: Path, data: dict) -> None:
    _write(path, yaml.safe_dump(data, sort_keys=False))


def _column(name: str, data_type: str = "String") -> dict:
    return {"name": name, "data_type": data_type, "description": f"{name} column"}


def _dbt_model(
    folder: Path, name: str, sql: str, columns: list[dict], **extra: Any
) -> None:
    _write_yaml(
        folder / f"{name}.yml",
        {"models": [{"name": name, **extra, "columns": columns}]},
    )
    _write(folder / f"{name}.sql", sql)


def _write_dbt_project(dbt: Path) -> None:
    """Write a dbt project that uses dbt's built-in schema naming.

    Raw models land in the target schema ``warehouse`` (``raw/events`` in
    ``warehouse_events``), core models in ``warehouse_core`` and the source in
    ``landing``.
    """
    _write_yaml(
        dbt / "dbt_project.yml",
        {
            "name": "sample",
            "models": {"sample": {"raw": {}, "core": {"+schema": "core"}}},
        },
    )
    _write_yaml(
        dbt / "profiles.yml",
        {
            "sample": {
                "target": "dev",
                "outputs": {"dev": {"type": "clickhouse", "schema": "warehouse"}},
            }
        },
    )
    models = dbt / "models"
    _write_yaml(
        models / "sources.yml",
        {
            "sources": [
                {
                    "name": "app_export",
                    "description": "App backend database.",
                    "schema": "landing",
                    "tables": [
                        {
                            "name": "users",
                            "description": "Registered users.",
                            "columns": [_column("id")],
                        }
                    ],
                }
            ]
        },
    )
    _dbt_model(
        models / "raw",
        "users",
        "select * from {{ source('app_export', 'users') }}",
        [_column("id")],
    )
    _dbt_model(
        models / "raw" / "events",
        "events",
        "select 1",
        [_column("event_id")],
        config={"schema": "events"},
    )
    _dbt_model(
        models / "core",
        "dim_users_act",
        "select * from {{ ref('users') }}",
        [_column("user_id", "UInt64"), _column("country_cd")],
        description="Current state of every user.",
    )
    _dbt_model(
        models / "core", "dim_countries_act", "select 1", [_column("country_cd")]
    )


def _entity(
    odm_id: str, name: str, pm_map: str, attributes: str, identifiers: str = ""
) -> str:
    return (
        XML_HEADER + f'<Entity id="{odm_id}" name="{name}">\n'
        "<propertyMap>\n"
        f'<property name="pm_map" value="{pm_map}"/>\n'
        "</propertyMap>\n"
        f"<attributes>\n{attributes}</attributes>\n"
        f"<identifiers>\n{identifiers}</identifiers>\n"
        "</Entity>\n"
    )


def _write_odm_project(root: Path) -> None:
    """Write ODM project ``v1`` in the Oracle Data Modeler file layout."""
    _write(root / "v1.dmd", "<project/>\n")
    model = root / "v1"
    bi = model / "businessinfo"

    _write(
        bi / "document" / "seg_0" / "DOC1.xml",
        XML_HEADER + '<BIDocument name="Users spec" id="DOC1">\n'
        "<reference>https://example.com/users</reference>\n</BIDocument>\n",
    )
    _write(
        bi / "email" / "seg_0" / "EM1.xml",
        XML_HEADER + '<BIEmail name="Data team mail" id="EM1">\n'
        "<emailAddress>data@example.com</emailAddress>\n</BIEmail>\n",
    )
    _write(
        bi / "url" / "seg_0" / "URL1.xml",
        XML_HEADER + '<BIResourceLocator name="Data team Slack" id="URL1">\n'
        "<url>https://slack.example.com/data</url>\n</BIResourceLocator>\n",
    )
    _write(
        bi / "contact" / "seg_0" / "CON1.xml",
        XML_HEADER + '<BIContact name="Data team" id="CON1">\n'
        "<emails>\n<email>EM1</email>\n</emails>\n"
        "<urls>\n<urls>URL1</urls>\n</urls>\n</BIContact>\n",
    )
    _write(
        bi / "party" / "seg_0" / "PTY1.xml",
        XML_HEADER + '<BIResponsibleParty name="Data owners" id="PTY1">\n'
        "<contacts>\n<contact>CON1</contact>\n</contacts>\n</BIResponsibleParty>\n",
    )

    entities = model / "logical" / "entity" / "seg_0"
    _write(
        entities / "E_USER.xml",
        XML_HEADER + '<Entity id="E_USER" name="user">\n'
        f"<comment><![CDATA[{USER_DESCRIPTION}]]></comment>\n"
        "<propertyMap>\n"
        '<property name="domain" value="IAM"/>\n'
        '<property name="pm_map" value="warehouse_core.dim_users_act"/>\n'
        '<property name="source_systems" value="mysql,app"/>\n'
        "</propertyMap>\n"
        '<documents usedDucuments="DOC1"/>\n'
        "<responsibleParties>\n<party>PTY1</party>\n</responsibleParties>\n"
        "<attributes>\n"
        '<Attribute name="user id" id="A_UID">\n'
        "<createdBy>cheli</createdBy>\n"
        "<createdTime>2026-01-26 04:12:15 UTC</createdTime>\n"
        "<comment><![CDATA[Surrogate user key.]]></comment>\n"
        "<logicalDatatype>LOGDT057</logicalDatatype>\n"
        "<propertyMap>\n"
        '<property name="pm_map" value="warehouse_core.dim_users_act.user_id"/>\n'
        "</propertyMap>\n"
        "</Attribute>\n"
        '<Attribute name="user country code" id="A_UCC">\n'
        "<referedAttribute>A_CC</referedAttribute>\n"
        "<logicalDatatype>LOGDT024</logicalDatatype>\n"
        "</Attribute>\n"
        "</attributes>\n"
        "<identifiers>\n"
        '<identifier name="user pk" id="ID_USER_PK">\n'
        "<pk>true</pk>\n"
        "<usedAttributes>\n<attributeRef>A_UID</attributeRef>\n</usedAttributes>\n"
        "</identifier>\n"
        "</identifiers>\n"
        "</Entity>\n",
    )
    _write(
        entities / "E_COUNTRY.xml",
        XML_HEADER + '<Entity id="E_COUNTRY" name="country">\n'
        "<comment><![CDATA[Country dictionary.]]></comment>\n"
        "<propertyMap>\n"
        '<property name="domain" value="Geo"/>\n'
        # warehouse_core.missing_table does not exist in the physical model
        '<property name="pm_map" value="warehouse_core.dim_countries_act,'
        'warehouse_core.missing_table"/>\n'
        "</propertyMap>\n"
        "<attributes>\n"
        '<Attribute name="country code" id="A_CC">\n'
        "<logicalDatatype>LOGDT024</logicalDatatype>\n"
        "<sensitiveType>Not sensitive</sensitiveType>\n"
        "<propertyMap>\n"
        '<property name="pm_map" value="warehouse_core.dim_countries_act.country_cd"/>\n'
        "</propertyMap>\n"
        "</Attribute>\n"
        "</attributes>\n"
        "</Entity>\n",
    )
    _write(
        model / "logical" / "relation" / "seg_0" / "R1.xml",
        XML_HEADER + '<Relation name="user lives in country" id="R1">\n'
        "<comment><![CDATA[Each user has one country.]]></comment>\n"
        "<optionalSource>false</optionalSource>\n"
        "<optionalTarget>true</optionalTarget>\n"
        "<sourceCardinality>1</sourceCardinality>\n"
        "<sourceEntity>E_COUNTRY</sourceEntity>\n"
        "<targetCardinalityString>*</targetCardinalityString>\n"
        "<targetEntity>E_USER</targetEntity>\n"
        "<propertyMap>\n"
        '<property name="pm_map" value="warehouse_core.dim_users_act.country_cd"/>\n'
        "</propertyMap>\n"
        "</Relation>\n",
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Directory with a dbt project, an ODM project, ``dg_kit.yml`` and a convention."""
    _write_dbt_project(tmp_path / "dbt")
    _write_odm_project(tmp_path / "lm")
    _write_yaml(
        tmp_path / "dg_kit.yml",
        {
            "name": "Sample Model",
            "version": "v1",
            "logical_model": {"path": (tmp_path / "lm").as_posix()},
            "physical_model": {"path": (tmp_path / "dbt").as_posix()},
        },
    )
    _write_yaml(tmp_path / "dg_kit.convention.yml", CONVENTION)
    return tmp_path


def _export(project: Path, *args: str) -> int:
    return main(
        [
            "--config",
            str(project / "dg_kit.yml"),
            "export",
            "--convention",
            str(project / "dg_kit.convention.yml"),
            *args,
        ]
    )


@pytest.fixture
def exported(project: Path) -> dict[str, Any]:
    output = project / "out" / "model.yaml"
    assert _export(project, "-o", str(output)) == 0
    return yaml.safe_load(output.read_text(encoding="utf-8"))


def _by_nk(records: list[dict]) -> dict[str, dict]:
    return {record["nk"]: record for record in records}


# Fields that reference other objects, and the sections they point to.
REFERENCE_TARGETS = {
    "entity_id": [("logical_model", "entities")],
    "source_entity_id": [("logical_model", "entities")],
    "target_entity_id": [("logical_model", "entities")],
    "attribute_id": [("logical_model", "attributes")],
    "attribute_ids": [("logical_model", "attributes")],
    "pm_object_ids": [("physical_model", "tables"), ("physical_model", "columns")],
    "layer_id": [("physical_model", "layers")],
    "schema_id": [("physical_model", "schemas")],
    "schema_ids": [("physical_model", "schemas")],
    "table_id": [("physical_model", "tables")],
    "dependent_table_id": [("physical_model", "tables")],
    "dependency_table_id": [("physical_model", "tables")],
    "history_of_table_id": [("physical_model", "tables")],
    "responsible_party_ids": [("business_information", "teams")],
    "document_ids": [("business_information", "documents")],
    "contact_ids": [("business_information", "contacts")],
    "email_ids": [("business_information", "emails")],
    "url_ids": [("business_information", "urls")],
}


def test_export_writes_all_sections(exported: dict[str, Any]) -> None:
    assert list(exported) == [
        "metadata",
        "logical_model",
        "physical_model",
        "business_information",
    ]
    assert exported["metadata"] == {
        "name": "Sample Model",
        "version": "v1",
        "dg_kit_version": dg_kit.__version__,
        "export_schema_version": EXPORT_SCHEMA_VERSION,
    }
    assert list(exported["logical_model"]) == [
        "entities",
        "attributes",
        "identifiers",
        "relations",
        "dependencies",
    ]
    assert list(exported["physical_model"]) == [
        "platform",
        "layers",
        "schemas",
        "tables",
        "columns",
        "dependencies",
    ]
    assert list(exported["business_information"]) == [
        "teams",
        "contacts",
        "emails",
        "urls",
        "documents",
    ]


@pytest.mark.parametrize(
    ("scope", "sections"),
    [
        ("logical", ("logical_model",)),
        ("logical-physical", ("logical_model", "physical_model")),
        ("physical", ("physical_model",)),
        ("full", ("logical_model", "physical_model", "business_information")),
    ],
)
def test_export_scope_selects_sections(
    project: Path, exported: dict[str, Any], scope: str, sections: tuple[str, ...]
) -> None:
    output = project / "scoped.yaml"
    assert _export(project, "--scope", scope, "-o", str(output)) == 0

    data = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert list(data) == ["metadata", *sections]
    expected = {section: exported[section] for section in data}
    if "logical_model" in sections:
        for record_type in ("entities", "attributes", "relations"):
            for record in expected["logical_model"][record_type]:
                # references into sections that are not exported are left out
                if "business_information" not in sections:
                    del record["responsible_party_ids"]
                    del record["document_ids"]
                if "physical_model" not in sections:
                    del record["pm_object_ids"]
    assert data == expected


def test_every_reference_points_to_an_exported_object(
    exported: dict[str, Any],
) -> None:
    for section in ("logical_model", "physical_model", "business_information"):
        for records in exported[section].values():
            if not isinstance(records, list):
                continue
            for record in records:
                for field, value in record.items():
                    if not (field.endswith("_id") or field.endswith("_ids")):
                        continue
                    assert field in REFERENCE_TARGETS, f"unregistered reference {field}"
                    targets = {
                        target["id"]
                        for target_section, name in REFERENCE_TARGETS[field]
                        for target in exported[target_section][name]
                    }
                    if value is None:  # an optional reference that is not set
                        continue
                    values = value if isinstance(value, list) else [value]
                    assert set(values) <= targets, f"{section}.{field}: {values}"


def test_logical_model_content(exported: dict[str, Any]) -> None:
    lm = exported["logical_model"]
    entities = _by_nk(lm["entities"])
    attributes = _by_nk(lm["attributes"])
    tables = _by_nk(exported["physical_model"]["tables"])
    columns = _by_nk(exported["physical_model"]["columns"])
    teams = _by_nk(exported["business_information"]["teams"])
    documents = _by_nk(exported["business_information"]["documents"])

    user = entities["user"]
    assert user["description"] == USER_DESCRIPTION
    assert user["domain"] == "IAM"
    assert user["source_systems"] == ["mysql", "app"]
    assert user["pm_object_ids"] == [tables["warehouse_core.dim_users_act"]["id"]]
    assert user["responsible_party_ids"] == [teams["Data owners"]["id"]]
    assert user["document_ids"] == [documents["Users spec"]["id"]]

    user_id = attributes["user.user id"]
    assert user_id["name"] == "user id"
    assert user_id["entity_id"] == user["id"]
    assert user_id["data_type"] == "UNIQUEIDENTIFIER"
    assert user_id["created_by"] == "cheli"
    assert user_id["created_time"] == "2026-01-26T04:12:15+00:00"
    assert user_id["pm_object_ids"] == [
        columns["warehouse_core.dim_users_act.user_id"]["id"]
    ]
    # attributes inherit the responsible parties of their entity
    assert user_id["responsible_party_ids"] == user["responsible_party_ids"]

    # a foreign-key attribute is exported as a dependency, not as an attribute
    assert "user.user country code" not in attributes
    assert lm["dependencies"] == [
        {
            "entity_id": user["id"],
            "attribute_id": attributes["country.country code"]["id"],
        }
    ]

    (identifier,) = lm["identifiers"]
    assert identifier["nk"] == "user.user pk"
    assert identifier["name"] == "user pk"
    assert identifier["entity_id"] == user["id"]
    assert identifier["is_pk"] is True
    assert identifier["attribute_ids"] == [user_id["id"]]

    (relation,) = lm["relations"]
    assert relation["source_entity_id"] == entities["country"]["id"]
    assert relation["target_entity_id"] == user["id"]
    assert relation["optional_source"] is False
    assert relation["optional_target"] is True
    assert relation["source_cardinality"] == "1"
    assert relation["target_cardinality"] == "*"
    assert relation["pm_object_ids"] == [
        columns["warehouse_core.dim_users_act.country_cd"]["id"]
    ]


def test_physical_model_content(exported: dict[str, Any]) -> None:
    pm = exported["physical_model"]
    layers = _by_nk(pm["layers"])
    schemas = _by_nk(pm["schemas"])
    tables = _by_nk(pm["tables"])
    columns = _by_nk(pm["columns"])

    assert pm["platform"] == "clickhouse"
    assert set(layers) == {"app_export", "raw", "core"}
    assert set(schemas) == {
        "landing",
        "warehouse",
        "warehouse_events",
        "warehouse_core",
    }
    assert layers["app_export"]["is_landing"] is True
    assert layers["core"]["is_landing"] is False
    # one layer can span several schemas
    assert layers["raw"]["schema_ids"] == [
        schemas["warehouse"]["id"],
        schemas["warehouse_events"]["id"],
    ]
    assert layers["core"]["schema_ids"] == [schemas["warehouse_core"]["id"]]
    assert schemas["landing"] == {
        "id": schemas["landing"]["id"],
        "nk": "landing",
        "name": "landing",
    }

    source = tables["landing.users"]
    assert source["layer_id"] == layers["app_export"]["id"]
    assert source["schema_id"] == schemas["landing"]["id"]
    assert tables["warehouse_events.events"]["layer_id"] == layers["raw"]["id"]
    assert all(table["history_of_table_id"] is None for table in tables.values())

    # a dbt source's description describes the source system, its landing layer
    assert layers["app_export"]["description"] == "App backend database."
    assert layers["core"]["description"] == ""
    assert tables["landing.users"]["description"] == "Registered users."
    assert tables["warehouse_core.dim_users_act"] == {
        "id": tables["warehouse_core.dim_users_act"]["id"],
        "nk": "warehouse_core.dim_users_act",
        "name": "dim_users_act",
        "layer_id": layers["core"]["id"],
        "schema_id": schemas["warehouse_core"]["id"],
        "history_of_table_id": None,
        "description": "Current state of every user.",
    }
    assert tables["warehouse_core.dim_countries_act"]["description"] == ""
    assert columns["warehouse_core.dim_users_act.user_id"] == {
        "id": columns["warehouse_core.dim_users_act.user_id"]["id"],
        "nk": "warehouse_core.dim_users_act.user_id",
        "name": "user_id",
        "table_id": tables["warehouse_core.dim_users_act"]["id"],
        "layer_id": layers["core"]["id"],
        "schema_id": schemas["warehouse_core"]["id"],
        "data_type": "UInt64",
        "description": "user_id column",
    }
    assert pm["dependencies"] == [
        {
            "dependent_table_id": tables["warehouse.users"]["id"],
            "dependency_table_id": tables["landing.users"]["id"],
        },
        {
            "dependent_table_id": tables["warehouse_core.dim_users_act"]["id"],
            "dependency_table_id": tables["warehouse.users"]["id"],
        },
    ]


def _add_users_history(
    project: Path, *, table_history: bool, hist_only: str = ""
) -> None:
    """Add ``core.dim_users_hist``, the history behind ``dim_users_act``.

    ``valid_from_dttm`` exists only in the history table and is a technical
    field; ``hist_only`` adds another history-only column.
    """
    core = project / "dbt" / "models" / "core"
    columns = [_column("user_id", "UInt64"), _column("country_cd")]
    columns.append(_column("valid_from_dttm", "DateTime"))
    if hist_only:
        columns.append(_column(hist_only))
    _dbt_model(core, "dim_users_hist", "select * from {{ ref('users') }}", columns)
    _write(core / "dim_users_act.sql", "select * from {{ ref('dim_users_hist') }}")

    convention = {**CONVENTION, "technical_fields": {"core": ["valid_from_dttm"]}}
    _write_yaml(project / "dg_kit.convention.yml", convention)
    if table_history:
        config_path = project / "dg_kit.yml"
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        config["physical_model"]["table_history"] = [
            {"history": "^dim_(?P<name>.+)_hist$", "current": "dim_{name}_act"}
        ]
        _write_yaml(config_path, config)


def test_history_table_is_covered_by_its_current_table(project: Path) -> None:
    _add_users_history(project, table_history=True)
    output = project / "model.yaml"

    assert _export(project, "-o", str(output)) == 0

    pm = yaml.safe_load(output.read_text(encoding="utf-8"))["physical_model"]
    tables = _by_nk(pm["tables"])
    assert (
        tables["warehouse_core.dim_users_hist"]["history_of_table_id"]
        == (tables["warehouse_core.dim_users_act"]["id"])
    )
    assert tables["warehouse_core.dim_users_act"]["history_of_table_id"] is None


def test_without_table_history_the_history_table_needs_its_own_mapping(
    project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _add_users_history(project, table_history=False)

    with caplog.at_level(logging.ERROR):
        assert _export(project, "-o", str(project / "model.yaml")) == 1

    assert "not used in LM: warehouse_core.dim_users_hist.user_id" in caplog.text
    assert "dim_users_act from core layer depends on dim_users_hist" in caplog.text


def test_history_only_columns_still_need_a_mapping(
    project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _add_users_history(project, table_history=True, hist_only="city_nm")

    with caplog.at_level(logging.ERROR):
        assert _export(project, "-o", str(project / "model.yaml")) == 1

    assert "not used in LM: warehouse_core.dim_users_hist.city_nm" in caplog.text
    assert "dim_users_hist.user_id" not in caplog.text
    assert "depends on" not in caplog.text


def test_business_information_content(exported: dict[str, Any]) -> None:
    bi = exported["business_information"]
    contacts = _by_nk(bi["contacts"])
    emails = _by_nk(bi["emails"])
    urls = _by_nk(bi["urls"])

    (team,) = bi["teams"]
    assert team["contact_ids"] == [contacts["Data team"]["id"]]
    assert contacts["Data team"]["email_ids"] == [emails["Data team mail"]["id"]]
    assert contacts["Data team"]["url_ids"] == [urls["Data team Slack"]["id"]]
    assert emails["Data team mail"]["email_address"] == "data@example.com"
    assert urls["Data team Slack"]["url"] == "https://slack.example.com/data"


def test_same_names_in_different_entities_stay_distinct(project: Path) -> None:
    _write(
        project / "lm/v1/logical/entity/seg_0/E_CITY.xml",
        _entity(
            "E_CITY",
            "city",
            "",
            '<Attribute name="country code" id="A_CITY_CC">\n'
            "<logicalDatatype>LOGDT024</logicalDatatype>\n"
            "</Attribute>\n",
            '<identifier name="user pk" id="ID_CITY_PK">\n'
            "<pk>true</pk>\n"
            "<usedAttributes>\n<attributeRef>A_CITY_CC</attributeRef>\n"
            "</usedAttributes>\n</identifier>\n",
        ),
    )
    config = yaml.safe_load((project / "dg_kit.yml").read_text(encoding="utf-8"))
    pm = parse_physical_model(config)
    snapshot = build_snapshot(
        "Sample Model", "v1", pm, parse_odm_project(config, pm).get_model("v1"), None
    )

    lm = snapshot["logical_model"]
    attributes = [a for a in lm["attributes"] if a["name"] == "country code"]
    identifiers = [i for i in lm["identifiers"] if i["name"] == "user pk"]
    assert [a["nk"] for a in attributes] == [
        "city.country code",
        "country.country code",
    ]
    assert [i["nk"] for i in identifiers] == ["city.user pk", "user.user pk"]
    assert len({a["id"] for a in attributes}) == 2
    assert len({i["id"] for i in identifiers}) == 2


def test_export_is_deterministic_and_sorted(project: Path) -> None:
    first, second = project / "first.yaml", project / "second.yaml"
    _export(project, "-o", str(first))
    _export(project, "-o", str(second))

    assert first.read_bytes() == second.read_bytes()

    data = yaml.safe_load(first.read_text(encoding="utf-8"))
    for section in ("logical_model", "physical_model", "business_information"):
        for name, records in data[section].items():
            if isinstance(records, list) and records and "nk" in records[0]:
                nks = [record["nk"] for record in records]
                assert nks == sorted(nks), f"{section}.{name} is not sorted"


def test_multiline_text_is_written_as_a_literal_block(project: Path) -> None:
    output = project / "model.yaml"
    _export(project, "-o", str(output))

    text = output.read_text(encoding="utf-8")
    assert "description: |-\n" in text
    assert b"\r\n" not in output.read_bytes()


def test_output_dash_writes_to_stdout(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.chdir(project)

    assert _export(project, "-o", "-") == 0

    data = yaml.safe_load(capsys.readouterr().out)
    assert data["metadata"]["name"] == "Sample Model"
    assert not (project / "dg_kit_export.yaml").exists()


def test_default_output_file_and_convention(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(project)

    assert main(["export"]) == 0

    data = yaml.safe_load((project / "dg_kit_export.yaml").read_text(encoding="utf-8"))
    assert data["metadata"]["version"] == "v1"


@pytest.mark.parametrize("scope", ["logical", "full"])
def test_export_requires_a_passing_validation(project: Path, scope: str) -> None:
    convention = {**CONVENTION, "rules": {**CONVENTION["rules"]}}
    convention["rules"]["allowed_dependencies"] = {
        **CONVENTION["rules"]["allowed_dependencies"],
        "rules": {"raw": ["app_export"], "core": []},
    }
    _write_yaml(project / "dg_kit.convention.yml", convention)
    output = project / "model.yaml"

    assert _export(project, "--scope", scope, "-o", str(output)) == 1
    assert not output.exists()


def test_export_stops_when_a_schema_cannot_be_resolved(
    project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _write_yaml(
        project / "dbt" / "dbt_project.yml",
        {
            "name": "sample",
            "models": {"sample": {"raw": {}, "core": {"+schema": "{{ var('c') }}"}}},
        },
    )
    output = project / "model.yaml"

    with caplog.at_level(logging.ERROR):
        assert _export(project, "-o", str(output)) == 1

    assert "model dim_users_act: cannot resolve schema" in caplog.text
    assert not output.exists()


def test_unknown_format_is_rejected(project: Path) -> None:
    with pytest.raises(SystemExit):
        _export(project, "--format", "csv")


def test_unknown_scope_is_rejected(project: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        _export(project, "--scope", "business")
    assert exc.value.code == 2


def test_wrong_pm_map_is_logged_and_left_out(
    project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    output = project / "model.yaml"
    with caplog.at_level(logging.WARNING):
        _export(project, "-o", str(output))

    assert "There is no warehouse_core.missing_table in Physical Model" in caplog.text
    data = yaml.safe_load(output.read_text(encoding="utf-8"))
    country = _by_nk(data["logical_model"]["entities"])["country"]
    tables = _by_nk(data["physical_model"]["tables"])
    assert country["pm_object_ids"] == [
        tables["warehouse_core.dim_countries_act"]["id"]
    ]


def test_snapshot_contains_only_builtin_types(project: Path) -> None:
    config = yaml.safe_load((project / "dg_kit.yml").read_text(encoding="utf-8"))
    pm = parse_physical_model(config)
    odm_project = parse_odm_project(config, pm)
    snapshot = build_snapshot(
        "Sample Model", "v1", pm, odm_project.get_model("v1"), odm_project.get_bi("v1")
    )

    def check(value: Any, path: str) -> None:
        assert type(value) in (dict, list, str, int, bool, type(None)), (
            f"{path}: {type(value).__name__}"
        )
        if isinstance(value, dict):
            for key, item in value.items():
                assert type(key) is str
                check(item, f"{path}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                check(item, f"{path}[{index}]")

    check(snapshot, "snapshot")


def test_cli_does_not_import_notion_until_needed() -> None:
    code = (
        "import sys, dg_kit.cli; "
        "loaded = [m for m in sys.modules if 'notion' in m]; "
        "assert not loaded, loaded"
    )
    env = {**os.environ, "PYTHONPATH": str(Path(dg_kit.__file__).parents[1])}

    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True
    )

    assert result.returncode == 0, result.stderr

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


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_yaml(path: Path, data: dict) -> None:
    _write(path, yaml.safe_dump(data, sort_keys=False))


def _column(name: str, data_type: str = "String") -> dict:
    return {"name": name, "data_type": data_type, "description": f"{name} column"}


def _dbt_model(folder: Path, name: str, sql: str, columns: list[dict]) -> None:
    _write_yaml(
        folder / f"{name}.yml", {"models": [{"name": name, "columns": columns}]}
    )
    _write(folder / f"{name}.sql", sql)


def _write_dbt_project(dbt: Path) -> None:
    _write_yaml(
        dbt / "dbt_project.yml",
        {"name": "sample", "models": {"sample": {"raw": {}, "core": {}}}},
    )
    models = dbt / "models"
    _write_yaml(
        models / "sources.yml",
        {
            "sources": [
                {
                    "name": "app_export",
                    "tables": [{"name": "users", "columns": [_column("id")]}],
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
        models / "core",
        "dim_users_act",
        "select * from {{ ref('users') }}",
        [_column("user_id", "UInt64"), _column("country_cd")],
    )
    _dbt_model(
        models / "core", "dim_countries_act", "select 1", [_column("country_cd")]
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
        '<property name="pm_map" value="core.dim_users_act"/>\n'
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
        '<property name="pm_map" value="core.dim_users_act.user_id"/>\n'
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
        # core.missing_table does not exist in the physical model
        '<property name="pm_map" value="core.dim_countries_act,core.missing_table"/>\n'
        "</propertyMap>\n"
        "<attributes>\n"
        '<Attribute name="country code" id="A_CC">\n'
        "<logicalDatatype>LOGDT024</logicalDatatype>\n"
        "<sensitiveType>Not sensitive</sensitiveType>\n"
        "<propertyMap>\n"
        '<property name="pm_map" value="core.dim_countries_act.country_cd"/>\n'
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
        '<property name="pm_map" value="core.dim_users_act.country_cd"/>\n'
        "</propertyMap>\n"
        "</Relation>\n",
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Directory with a dbt project, an ODM project and ``dg_kit.yml``."""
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
    return tmp_path


def _export(project: Path, *args: str) -> int:
    return main(["--config", str(project / "dg_kit.yml"), "export", *args])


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
    "table_id": [("physical_model", "tables")],
    "dependent_table_id": [("physical_model", "tables")],
    "dependency_table_id": [("physical_model", "tables")],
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
        "layers",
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


def test_every_reference_points_to_an_exported_object(
    exported: dict[str, Any],
) -> None:
    for section in ("logical_model", "physical_model", "business_information"):
        for records in exported[section].values():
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
    assert user["pm_object_ids"] == [tables["core.dim_users_act"]["id"]]
    assert user["responsible_party_ids"] == [teams["Data owners"]["id"]]
    assert user["document_ids"] == [documents["Users spec"]["id"]]

    user_id = attributes["user id"]
    assert user_id["entity_id"] == user["id"]
    assert user_id["data_type"] == "UNIQUEIDENTIFIER"
    assert user_id["created_by"] == "cheli"
    assert user_id["created_time"] == "2026-01-26T04:12:15"
    assert user_id["pm_object_ids"] == [columns["core.dim_users_act.user_id"]["id"]]
    # attributes inherit the responsible parties of their entity
    assert user_id["responsible_party_ids"] == user["responsible_party_ids"]

    # a foreign-key attribute is exported as a dependency, not as an attribute
    assert "user country code" not in attributes
    assert lm["dependencies"] == [
        {"entity_id": user["id"], "attribute_id": attributes["country code"]["id"]}
    ]

    (identifier,) = lm["identifiers"]
    assert identifier["nk"] == "user pk"
    assert identifier["entity_id"] == user["id"]
    assert identifier["is_pk"] is True
    assert identifier["attribute_ids"] == [user_id["id"]]

    (relation,) = lm["relations"]
    assert relation["source_entity_id"] == entities["country"]["id"]
    assert relation["target_entity_id"] == user["id"]
    assert relation["source_cardinality"] == "1"
    assert relation["target_cardinality"] == "*"
    assert relation["pm_object_ids"] == [columns["core.dim_users_act.country_cd"]["id"]]


def test_physical_model_content(exported: dict[str, Any]) -> None:
    pm = exported["physical_model"]
    layers = _by_nk(pm["layers"])
    tables = _by_nk(pm["tables"])
    columns = _by_nk(pm["columns"])

    assert layers["app_export"]["is_landing"] is True
    assert layers["core"]["is_landing"] is False
    assert tables["core.dim_users_act"]["layer_id"] == layers["core"]["id"]
    assert columns["core.dim_users_act.user_id"] == {
        "id": columns["core.dim_users_act.user_id"]["id"],
        "nk": "core.dim_users_act.user_id",
        "name": "user_id",
        "table_id": tables["core.dim_users_act"]["id"],
        "layer_id": layers["core"]["id"],
        "data_type": "UInt64",
        "description": "user_id column",
    }
    assert pm["dependencies"] == [
        {
            "dependent_table_id": tables["core.dim_users_act"]["id"],
            "dependency_table_id": tables["raw.users"]["id"],
        },
        {
            "dependent_table_id": tables["raw.users"]["id"],
            "dependency_table_id": tables["app_export.users"]["id"],
        },
    ]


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


def test_export_is_deterministic_and_sorted(project: Path) -> None:
    first, second = project / "first.yaml", project / "second.yaml"
    _export(project, "-o", str(first))
    _export(project, "-o", str(second))

    assert first.read_bytes() == second.read_bytes()

    data = yaml.safe_load(first.read_text(encoding="utf-8"))
    for section in ("logical_model", "physical_model", "business_information"):
        for name, records in data[section].items():
            if records and "nk" in records[0]:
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


def test_default_output_file(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(project)

    assert _export(project) == 0

    data = yaml.safe_load((project / "dg_kit_export.yaml").read_text(encoding="utf-8"))
    assert data["metadata"]["version"] == "v1"


def test_unknown_format_is_rejected(project: Path) -> None:
    with pytest.raises(SystemExit):
        _export(project, "--format", "csv")


def test_wrong_pm_map_is_logged_and_left_out(
    project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    output = project / "model.yaml"
    with caplog.at_level(logging.WARNING):
        _export(project, "-o", str(output))

    assert "There is no core.missing_table in Physical Model" in caplog.text
    data = yaml.safe_load(output.read_text(encoding="utf-8"))
    country = _by_nk(data["logical_model"]["entities"])["country"]
    tables = _by_nk(data["physical_model"]["tables"])
    assert country["pm_object_ids"] == [tables["core.dim_countries_act"]["id"]]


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

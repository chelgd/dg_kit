"""Tests for the dbt physical model parser and its config wiring."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import yaml

from dg_kit.base.physical_model import PhysicalModel, PhysicalModelError
from dg_kit.commands.common import parse_physical_model
from dg_kit.integrations.dbt.parser import SEED_LAYER_NAME, DBTParser


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_yaml(path: Path, data: dict) -> None:
    _write(path, yaml.safe_dump(data, sort_keys=False))


def _column(name: str, data_type: str | None = "String") -> dict:
    column = {"name": name, "description": f"{name} column"}
    if data_type is not None:
        column["data_type"] = data_type
    return column


def _model(path: Path, name: str, sql: str, columns: list[dict], **extra) -> None:
    _write_yaml(
        path / f"{name}.yml",
        {"models": [{"name": name, **extra, "columns": columns}]},
    )
    _write(path / f"{name}.sql", sql)


def _table_nks(pm: PhysicalModel) -> set[str]:
    return {table.nk for table in pm.tables.values()}


def _table(pm: PhysicalModel, nk: str):
    return next(table for table in pm.tables.values() if table.nk == nk)


def _dependency_nks(pm: PhysicalModel) -> set[tuple[str, str]]:
    return {
        (pm.tables[dependent_id].nk, pm.tables[dependency_id].nk)
        for dependent_id, dependency_ids in pm.dependencies.items()
        for dependency_id in dependency_ids
    }


def _update_project(dbt: Path, update) -> None:
    path = dbt / "dbt_project.yml"
    project = yaml.safe_load(path.read_text(encoding="utf-8"))
    update(project)
    _write_yaml(path, project)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Repository with a dbt project and a ``sources/`` folder outside it.

    With dbt's built-in naming and target schema ``warehouse``, raw models land
    in ``warehouse_raw``, core models in ``warehouse_core`` and interim models in
    ``warehouse``.
    """
    dbt = tmp_path / "transform" / "dbt"
    _write_yaml(
        dbt / "dbt_project.yml",
        {
            "name": "sample",
            "models": {
                # non-mapping "+" configs next to the project must be skipped
                "+on_schema_change": "append_new_columns",
                "+full_refresh": False,
                "sample": {
                    "raw": {"+schema": "raw"},
                    "core": {"+schema": "core"},
                    "interim": {},
                },
            },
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
    _model(
        models / "raw",
        "users",
        "select * from {{ source('app_export', 'users') }}",
        [_column("user_id")],
    )
    _model(
        models / "core",
        "dim_users_act",
        "select * from {{ ref('users') }}",
        [_column("user_id")],
    )
    _model(
        models / "core",
        "dim_scratch_act",
        "select 1",
        [_column("x")],
    )
    # legacy model: column "a" has no data_type, column "b" has neither field
    _model(
        models / "interim",
        "legacy",
        "select * from {{ ref('dim_users_act') }}",
        [_column("a", data_type=None), {"name": "b"}],
    )
    _write_yaml(
        tmp_path / "sources" / "app.yml",
        {
            "version": 2,
            "sources": [
                {
                    "name": "app_export",
                    "tables": [{"name": "users", "columns": [_column("id")]}],
                }
            ],
        },
    )
    return tmp_path


def _dbt(repo: Path) -> Path:
    return repo / "transform" / "dbt"


def _parser(repo: Path, **kwargs) -> DBTParser:
    return DBTParser(_dbt(repo), "v1", **kwargs)


def _sources(repo: Path) -> list[Path]:
    return [repo / "sources"]


# Layers, schemas and natural keys


def test_tables_are_keyed_by_schema_and_belong_to_a_layer(repo: Path) -> None:
    pm = _parser(repo, source_paths=_sources(repo)).parse_pm()

    assert pm.platform == "clickhouse"
    assert _table_nks(pm) == {
        "app_export.users",
        "warehouse_raw.users",
        "warehouse_core.dim_users_act",
        "warehouse_core.dim_scratch_act",
        "warehouse.legacy",
    }
    layers = {table.nk: pm.layers[table.layer_id].name for table in pm.tables.values()}
    assert layers == {
        "app_export.users": "app_export",
        "warehouse_raw.users": "raw",
        "warehouse_core.dim_users_act": "core",
        "warehouse_core.dim_scratch_act": "core",
        "warehouse.legacy": "interim",
    }
    source = _table(pm, "app_export.users")
    assert pm.layers[source.layer_id].is_landing is True
    assert pm.schemas[source.schema_id].name == "app_export"
    assert not pm.layers[_table(pm, "warehouse_raw.users").layer_id].is_landing


def test_columns_carry_the_layer_and_schema_of_their_table(repo: Path) -> None:
    pm = _parser(repo).parse_pm()

    column = next(
        c for c in pm.columns.values() if c.nk == "warehouse_raw.users.user_id"
    )
    table = pm.tables[column.table_id]
    assert (column.layer_id, column.schema_id) == (table.layer_id, table.schema_id)


def test_layer_and_schema_ids_do_not_collide(repo: Path) -> None:
    dbt = _dbt(repo)
    _update_project(dbt, lambda p: p["models"]["sample"]["core"].pop("+schema"))
    _write_yaml(
        dbt / "profiles.yml",
        {"sample": {"target": "dev", "outputs": {"dev": {"schema": "core"}}}},
    )

    pm = _parser(repo).parse_pm()

    (core_layer,) = [layer for layer in pm.layers.values() if layer.name == "core"]
    assert core_layer.id not in pm.schemas
    assert pm.schemas[_table(pm, "core.dim_users_act").schema_id].name == "core"


def test_one_layer_can_span_several_schemas_with_stable_ids(repo: Path) -> None:
    before = _parser(repo).parse_pm()
    raw_before = _table(before, "warehouse_raw.users")

    _model(
        _dbt(repo) / "models" / "raw" / "events",
        "events",
        "select * from {{ ref('users') }}",
        [_column("event_id")],
        config={"schema": "events"},
    )
    pm = _parser(repo).parse_pm()

    users = _table(pm, "warehouse_raw.users")
    events = _table(pm, "warehouse_events.events")
    assert users.layer_id == events.layer_id == raw_before.layer_id
    assert users.id == raw_before.id
    assert users.schema_id != events.schema_id
    assert {pm.schemas[s].name for s in pm.schema_ids_by_layer_id[users.layer_id]} == {
        "warehouse_raw",
        "warehouse_events",
    }
    assert ("warehouse_events.events", "warehouse_raw.users") in _dependency_nks(pm)


def test_source_and_model_layer_with_the_same_name_is_an_error(repo: Path) -> None:
    _write_yaml(
        _dbt(repo) / "models" / "sources.yml",
        {"sources": [{"name": "raw", "tables": [{"name": "users"}]}]},
    )

    with pytest.raises(PhysicalModelError, match="'raw' is both a dbt source"):
        _parser(repo).parse_pm()


def test_two_definitions_of_one_table_are_an_error(repo: Path) -> None:
    _write_yaml(
        _dbt(repo) / "models" / "sources.yml",
        {
            "sources": [
                {
                    "name": "app",
                    "schema": "warehouse_raw",
                    "tables": [{"name": "users"}],
                }
            ]
        },
    )

    with pytest.raises(PhysicalModelError, match="already defines"):
        _parser(repo).parse_pm()


# ref() and source() dependencies


def test_source_paths_directory_adds_sources_and_dependencies(repo: Path) -> None:
    pm = _parser(repo, source_paths=_sources(repo)).parse_pm()

    assert ("warehouse_raw.users", "app_export.users") in _dependency_nks(pm)
    assert ("warehouse_core.dim_users_act", "warehouse_raw.users") in _dependency_nks(
        pm
    )


def test_source_dependency_uses_the_source_name_not_the_schema(repo: Path) -> None:
    _write_yaml(
        repo / "sources" / "app.yml",
        {
            "sources": [
                {
                    "name": "app_export",
                    "schema": "landing",
                    "tables": [{"name": "users"}],
                }
            ]
        },
    )

    pm = _parser(repo, source_paths=_sources(repo)).parse_pm()

    assert ("warehouse_raw.users", "landing.users") in _dependency_nks(pm)


def test_ref_resolves_models_documented_in_a_shared_yml(repo: Path) -> None:
    core = _dbt(repo) / "models" / "core"
    _write_yaml(
        core / "schema.yml",
        {"models": [{"name": "stg_a"}, {"name": "stg_b"}, {"name": "fct_ab"}]},
    )
    _write(core / "stg_a.sql", "select 1")
    _write(core / "stg_b.sql", "select 2")
    _write(
        core / "fct_ab.sql",
        "select * from {{ ref('stg_a') }} join {{ ref('sample', 'stg_b') }}\n"
        "{# select * from {{ ref('dim_scratch_act') }} #}",
    )

    pm = _parser(repo).parse_pm()

    dependencies = _dependency_nks(pm)
    assert ("warehouse_core.fct_ab", "warehouse_core.stg_a") in dependencies
    assert ("warehouse_core.fct_ab", "warehouse_core.stg_b") in dependencies
    # a ref inside a Jinja comment is not a dependency
    assert ("warehouse_core.fct_ab", "warehouse_core.dim_scratch_act") not in (
        dependencies
    )


def test_seeds_documented_in_a_shared_yml_are_refable(repo: Path) -> None:
    dbt = _dbt(repo)
    _write(dbt / "seeds" / "platforms.csv", "name\nios\n")
    _write(dbt / "seeds" / "countries.csv", "code\nde\n")
    _write_yaml(
        dbt / "seeds" / "seeds.yml",
        {"seeds": [{"name": "platforms"}, {"name": "countries"}]},
    )
    _write(
        dbt / "models" / "core" / "dim_users_act.sql",
        "select * from {{ ref('users') }} join {{ ref('platforms') }}",
    )

    pm = _parser(repo).parse_pm()

    platforms = _table(pm, "warehouse.platforms")
    assert pm.layers[platforms.layer_id].name == SEED_LAYER_NAME
    assert ("warehouse_core.dim_users_act", "warehouse.platforms") in _dependency_nks(
        pm
    )


# Schema resolution without a manifest


def test_empty_config_sections_are_tolerated(repo: Path) -> None:
    dbt = _dbt(repo)
    _write(
        dbt / "dbt_project.yml",
        "name: sample\n"
        "seeds:\n"
        "  # nothing configured yet\n"
        "models:\n"
        "  sample:\n"
        "    raw:\n"
        "    core:\n",
    )
    _write(dbt / "seeds" / "platforms.csv", "name\nios\n")
    _write_yaml(dbt / "seeds" / "seeds.yml", {"seeds": [{"name": "platforms"}]})

    pm = _parser(repo).parse_pm()

    assert {"warehouse.users", "warehouse.platforms"} <= _table_nks(pm)


def test_env_var_schemas_are_resolved(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dbt = _dbt(repo)
    _update_project(
        dbt,
        lambda p: p["models"]["sample"]["raw"].update(
            {"+schema": "{{ env_var('RAW_SCHEMA', 'raw') }}"}
        ),
    )
    _write_yaml(
        dbt / "profiles.yml",
        {
            "sample": {
                "target": "dev",
                "outputs": {"dev": {"schema": "{{ env_var('DBT_SCHEMA', 'dbt') }}"}},
            }
        },
    )
    monkeypatch.setenv("RAW_SCHEMA", "landing")
    monkeypatch.delenv("DBT_SCHEMA", raising=False)

    pm = _parser(repo).parse_pm()

    assert "dbt_landing.users" in _table_nks(pm)
    assert pm.platform is None


@pytest.mark.parametrize(
    ("config", "schema"),
    [
        ("{{ config(schema='pii') }}", "warehouse_pii"),
        ('{{ config(materialized="table", schema="pii") }}', "warehouse_pii"),
        # meta keys and Jinja comments do not set the schema
        ("{{ config(meta={'schema': 'pii'}) }}", "warehouse_raw"),
        ("{# {{ config(schema='pii') }} #}", "warehouse_raw"),
    ],
)
def test_inline_config_schema(repo: Path, config: str, schema: str) -> None:
    _write(_dbt(repo) / "models/raw/users.sql", f"{config}\nselect 1")

    pm = _parser(repo).parse_pm()

    assert f"{schema}.users" in _table_nks(pm)


def test_unresolvable_schemas_are_all_reported(repo: Path) -> None:
    dbt = _dbt(repo)
    _write(dbt / "models/raw/users.sql", "{{ config(schema=var('s')) }}\nselect 1")
    _update_project(
        dbt,
        lambda p: p["models"]["sample"]["core"].update({"+schema": "{{ var('c') }}"}),
    )

    with pytest.raises(PhysicalModelError) as error:
        _parser(repo).parse_pm()

    message = str(error.value)
    assert "model users: cannot resolve schema" in message
    assert "model dim_users_act: cannot resolve schema" in message
    assert "model dim_scratch_act: cannot resolve schema" in message
    assert "dbt parse" in message


def test_missing_profile_is_an_error(repo: Path) -> None:
    (_dbt(repo) / "profiles.yml").unlink()

    with pytest.raises(PhysicalModelError, match="profiles.yml not found"):
        _parser(repo)


def test_custom_schema_macro_requires_a_manifest(repo: Path) -> None:
    _write(
        _dbt(repo) / "macros" / "naming.sql",
        "{% macro generate_schema_name(custom_schema_name, node) %}"
        "{{ custom_schema_name }}{% endmacro %}",
    )

    with pytest.raises(PhysicalModelError, match="overrides generate_schema_name"):
        _parser(repo)


@pytest.mark.parametrize("ignored", [True, False])
def test_ignored_or_commented_schema_macros_are_skipped(
    repo: Path, ignored: bool
) -> None:
    macro = (
        "{% macro generate_schema_name(custom_schema_name, node) %}"
        "{{ custom_schema_name }}{% endmacro %}"
    )
    macros = _dbt(repo) / "macros"
    if ignored:
        _write(macros / "archive" / "naming.sql", macro)
        parser = _parser(repo, ignore=["macros/archive/"])
    else:
        _write(macros / "naming.sql", "{# " + macro + " #}")
        parser = _parser(repo)

    assert "warehouse_raw.users" in _table_nks(parser.parse_pm())


# Schema resolution with a manifest


def _manifest_node(kind: str, name: str, schema: str, **extra) -> dict:
    return {
        "resource_type": kind,
        "package_name": "sample",
        "name": name,
        "schema": schema,
        **extra,
    }


def _write_manifest(path: Path, **overrides) -> Path:
    manifest = {
        "metadata": {"project_name": "sample", "adapter_type": "clickhouse"},
        "nodes": {
            "model.sample.users": _manifest_node("model", "users", "raw"),
            "model.sample.dim_users_act": _manifest_node(
                "model", "dim_users_act", "core"
            ),
            "model.sample.dim_scratch_act": _manifest_node(
                "model", "dim_scratch_act", "core"
            ),
            "model.sample.legacy": _manifest_node("model", "legacy", "dbt"),
            "model.other.users": {
                **_manifest_node("model", "users", "wrong_package"),
                "package_name": "other",
            },
        },
        "sources": {
            "source.sample.app_export.users": _manifest_node(
                "source", "users", "landing", source_name="app_export"
            )
        },
    }
    manifest.update(overrides)
    _write(path, json.dumps(manifest))
    return path


def test_manifest_schemas_are_used(repo: Path) -> None:
    dbt = _dbt(repo)
    (dbt / "profiles.yml").unlink()
    _write(
        dbt / "macros" / "naming.sql",
        "{% macro generate_schema_name(custom_schema_name, node) %}{% endmacro %}",
    )
    manifest = _write_manifest(repo / "manifest.json")

    pm = _parser(repo, source_paths=_sources(repo), manifest_path=manifest).parse_pm()

    assert pm.platform == "clickhouse"
    assert _table_nks(pm) == {
        "landing.users",
        "raw.users",
        "core.dim_users_act",
        "core.dim_scratch_act",
        "dbt.legacy",
    }
    assert ("raw.users", "landing.users") in _dependency_nks(pm)


def test_project_manifest_is_not_read_unless_configured(repo: Path) -> None:
    _write_manifest(_dbt(repo) / "target" / "manifest.json")

    pm = _parser(repo).parse_pm()

    assert "warehouse_raw.users" in _table_nks(pm)


def test_resources_missing_from_the_manifest_are_reported(repo: Path) -> None:
    manifest = _write_manifest(repo / "manifest.json")
    _model(_dbt(repo) / "models" / "core", "dim_new_act", "select 1", [])

    with pytest.raises(PhysicalModelError) as error:
        _parser(repo, manifest_path=manifest).parse_pm()

    assert "model dim_new_act: cannot resolve schema: it is not in the manifest" in (
        str(error.value)
    )


def test_resources_disabled_in_the_manifest_are_left_out(repo: Path) -> None:
    manifest = _write_manifest(
        repo / "manifest.json",
        disabled={
            "model.sample.dim_new_act": [
                _manifest_node("model", "dim_new_act", "core", config={})
            ],
            "source.sample.app_export.events": [
                _manifest_node("source", "events", "landing", source_name="app_export")
            ],
        },
    )
    _model(
        _dbt(repo) / "models" / "core",
        "dim_new_act",
        "select * from {{ ref('users') }}",
        [],
    )
    _write_yaml(
        repo / "sources" / "app.yml",
        {
            "sources": [
                {
                    "name": "app_export",
                    "tables": [{"name": "users"}, {"name": "events"}],
                }
            ]
        },
    )

    pm = _parser(repo, source_paths=_sources(repo), manifest_path=manifest).parse_pm()

    assert "core.dim_new_act" not in _table_nks(pm)
    assert "landing.events" not in _table_nks(pm)
    assert "landing.users" in _table_nks(pm)


@pytest.mark.parametrize(
    "disable",
    [
        "source table config",
        "source config",
        "model config",
        "project config",
        "inline config",
    ],
)
def test_disabled_resources_are_left_out_without_a_manifest(
    repo: Path, disable: str
) -> None:
    dbt = _dbt(repo)
    source = {"name": "app_export", "tables": [{"name": "users"}]}
    if disable == "source table config":
        source["tables"][0]["config"] = {"enabled": False}
    elif disable == "source config":
        source["config"] = {"enabled": False}
    _write_yaml(repo / "sources" / "app.yml", {"sources": [source]})
    if disable == "model config":
        _model(
            dbt / "models" / "raw",
            "users",
            "select 1",
            [],
            config={"enabled": False},
        )
    elif disable == "project config":
        _update_project(
            dbt, lambda p: p["models"]["sample"]["raw"].update({"+enabled": False})
        )
    elif disable == "inline config":
        _write(dbt / "models/raw/users.sql", "{{ config(enabled=false) }}\nselect 1")

    pm = _parser(repo, source_paths=_sources(repo)).parse_pm()

    expected_missing = (
        "app_export.users" if disable.startswith("source") else "warehouse_raw.users"
    )
    assert expected_missing not in _table_nks(pm)
    assert "warehouse_core.dim_users_act" in _table_nks(pm)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "dbt manifest not found"),
        ("{not json", "is not valid JSON"),
        ('{"metadata": {"project_name": "other"}}', "belongs to project 'other'"),
    ],
)
def test_unusable_manifest_is_an_error(
    repo: Path, content: str | None, message: str
) -> None:
    manifest = repo / "manifest.json"
    if content is not None:
        _write(manifest, content)

    with pytest.raises(PhysicalModelError, match=message):
        _parser(repo, manifest_path=manifest)


def test_parse_physical_model_reads_manifest_path(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_manifest(repo / "target" / "manifest.json")
    monkeypatch.chdir(repo)

    pm = parse_physical_model(
        {
            "version": "v1",
            "physical_model": {
                "path": "transform/dbt",
                "manifest_path": "target/manifest.json",
            },
        }
    )

    assert "raw.users" in _table_nks(pm)


# Files, ignore patterns and config wiring


def test_sources_outside_models_are_not_seen_by_default(repo: Path) -> None:
    pm = _parser(repo).parse_pm()

    assert "app_export.users" not in _table_nks(pm)


def test_source_paths_accepts_a_file(repo: Path) -> None:
    pm = _parser(repo, source_paths=[repo / "sources" / "app.yml"]).parse_pm()

    assert "app_export.users" in _table_nks(pm)


def test_missing_source_path_raises(repo: Path) -> None:
    with pytest.raises(FileNotFoundError, match="dbt source path not found"):
        _parser(repo, source_paths=[repo / "missing"])


def test_ignore_directory_skips_its_yml_and_sql(repo: Path) -> None:
    pm = _parser(repo, ignore=["models/interim/"]).parse_pm()

    assert "warehouse.legacy" not in _table_nks(pm)
    assert "warehouse_core.dim_users_act" in _table_nks(pm)


def test_ignore_supports_gitignore_negation(repo: Path) -> None:
    ignore = ["models/core/*", "!models/core/dim_users_act.*"]

    pm = _parser(repo, ignore=ignore).parse_pm()

    assert "warehouse_core.dim_users_act" in _table_nks(pm)
    assert "warehouse_core.dim_scratch_act" not in _table_nks(pm)


def test_ignoring_only_the_yml_of_a_model_names_the_sql(repo: Path) -> None:
    parser = _parser(repo, ignore=["models/interim/legacy.yml"])

    with pytest.raises(PhysicalModelError, match="ignore its .yml and .sql together"):
        parser.parse_pm()


def test_columns_without_data_type_or_description_are_kept(
    repo: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="dg_kit.integrations.dbt.parser"):
        pm = _parser(repo).parse_pm()

    columns = {column.nk: column for column in pm.columns.values()}
    assert columns["warehouse.legacy.a"].data_type == ""
    assert columns["warehouse.legacy.b"].data_type == ""
    assert columns["warehouse.legacy.b"].description == ""
    assert "warehouse.legacy has columns without data_type: a, b" in caplog.text


@pytest.mark.parametrize(
    "kwargs",
    [{"ignore": "models/interim/"}, {"source_paths": "sources"}],
)
def test_single_value_instead_of_list_is_rejected(repo: Path, kwargs: dict) -> None:
    with pytest.raises(TypeError, match="must be a list"):
        _parser(repo, **kwargs)


def test_parse_physical_model_reads_config_relative_to_cwd(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    config = {
        "version": "v1",
        "physical_model": {
            "engine": "dbt",
            "path": "transform/dbt",
            "source_paths": ["sources"],
            "ignore": ["models/interim/"],
        },
    }

    pm = parse_physical_model(config)

    assert "app_export.users" in _table_nks(pm)
    assert "warehouse.legacy" not in _table_nks(pm)


def test_parse_physical_model_without_optional_keys(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)

    pm = parse_physical_model(
        {"version": "v1", "physical_model": {"path": "transform/dbt"}}
    )

    assert "warehouse.legacy" in _table_nks(pm)


# History tables

HISTORY_RULES = [{"history": "^dim_(?P<name>.+)_hist$", "current": "dim_{name}_act"}]


def _add_history_models(repo: Path) -> None:
    models = _dbt(repo) / "models"
    _model(
        models / "core",
        "dim_users_hist",
        "select * from {{ ref('users') }}",
        [_column("user_id"), _column("valid_from_dttm")],
    )
    _write(
        models / "core" / "dim_users_act.sql",
        "select * from {{ ref('dim_users_hist') }}",
    )
    # no dim_orphan_act exists
    _model(models / "core", "dim_orphan_hist", "select 1", [_column("x")])
    # dim_scratch_act is in warehouse_core, this one in warehouse_raw
    _model(models / "raw", "dim_scratch_hist", "select 1", [_column("x")])


def test_history_tables_are_linked_to_their_current_table(repo: Path) -> None:
    _add_history_models(repo)

    pm = _parser(repo, table_history=HISTORY_RULES).parse_pm()

    act = _table(pm, "warehouse_core.dim_users_act")
    hist = _table(pm, "warehouse_core.dim_users_hist")
    assert hist.history_of_table_id == act.id
    assert act.history_of_table_id is None
    assert pm.current_twin(hist) == act
    assert pm.tables[hist.id] is hist
    assert pm.all_dbt_tables_by_model["dim_users_hist"] is hist
    assert _table(pm, "warehouse_core.dim_orphan_hist").history_of_table_id is None
    assert _table(pm, "warehouse_raw.dim_scratch_hist").history_of_table_id is None

    columns = {column.nk: column for column in pm.columns.values()}
    assert (
        pm.current_twin(columns["warehouse_core.dim_users_hist.user_id"])
        == (columns["warehouse_core.dim_users_act.user_id"])
    )
    assert (
        pm.current_twin(columns["warehouse_core.dim_users_hist.valid_from_dttm"])
        is None
    )
    assert pm.current_twin(columns["warehouse_core.dim_users_act.user_id"]) is None


def test_tables_are_not_linked_without_rules(repo: Path) -> None:
    _add_history_models(repo)

    pm = _parser(repo).parse_pm()

    assert all(table.history_of_table_id is None for table in pm.tables.values())


def test_parse_physical_model_reads_table_history(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_history_models(repo)
    monkeypatch.chdir(repo)

    pm = parse_physical_model(
        {
            "version": "v1",
            "physical_model": {"path": "transform/dbt", "table_history": HISTORY_RULES},
        }
    )

    assert _table(pm, "warehouse_core.dim_users_hist").history_of_table_id is not None


@pytest.mark.parametrize(
    ("table_history", "message"),
    [
        ([{"history": "^dim_(.+)_hist$"}], "exactly the keys"),
        ([{"history": "dim_(", "current": "x"}], "not a valid regular expression"),
        ([{"history": "^dim_(.+)_hist$", "current": "dim_{name}_act"}], r"\['name'\]"),
    ],
)
def test_malformed_table_history_is_an_error(
    repo: Path, table_history: list, message: str
) -> None:
    with pytest.raises(PhysicalModelError, match=message):
        _parser(repo, table_history=table_history)


def test_table_history_must_be_a_list(repo: Path) -> None:
    with pytest.raises(TypeError, match="must be a list"):
        _parser(repo, table_history=HISTORY_RULES[0])


# Descriptions


def _describe_sources(repo: Path, description: str, table_description: str) -> None:
    _write_yaml(
        repo / "sources" / "app.yml",
        {
            "sources": [
                {
                    "name": "app_export",
                    "description": description,
                    "tables": [
                        {
                            "name": "users",
                            "description": table_description,
                            "columns": [{"name": "id", "description": "Source id\n"}],
                        }
                    ],
                }
            ]
        },
    )


def test_descriptions_come_from_yaml(repo: Path) -> None:
    dbt = _dbt(repo)
    _describe_sources(repo, "App backend database.\n", "  Registered users.\n")
    _model(
        dbt / "models" / "raw",
        "users",
        "select * from {{ source('app_export', 'users') }}",
        [{"name": "user_id", "description": "User key\n"}],
        description="Users from the app.",
    )
    _write(dbt / "seeds" / "platforms.csv", "name\nios\n")
    _write_yaml(
        dbt / "seeds" / "seeds.yml",
        {"seeds": [{"name": "platforms", "description": "Platforms."}]},
    )

    pm = _parser(repo, source_paths=_sources(repo)).parse_pm()

    source = _table(pm, "app_export.users")
    assert source.description == "Registered users."
    # a dbt source describes its source system: the landing layer
    assert pm.layers[source.layer_id].description == "App backend database."
    users = _table(pm, "warehouse_raw.users")
    assert users.description == "Users from the app."
    assert pm.layers[users.layer_id].description == ""
    assert _table(pm, "warehouse.platforms").description == "Platforms."
    assert _table(pm, "warehouse_core.dim_scratch_act").description == ""
    columns = {column.nk: column for column in pm.columns.values()}
    assert columns["app_export.users.id"].description == "Source id"
    assert columns["warehouse_raw.users.user_id"].description == "User key"


def test_manifest_descriptions_are_rendered(repo: Path) -> None:
    _describe_sources(repo, "{{ doc('app') }}", "{{ doc('app_users') }}")
    _model(
        _dbt(repo) / "models" / "raw",
        "users",
        "select * from {{ source('app_export', 'users') }}",
        [
            {"name": "user_id", "description": "{{ doc('user_id') }}"},
            {"name": "note", "description": "Only in YAML."},
        ],
        description="{{ doc('users') }}",
    )
    manifest_path = _write_manifest(repo / "manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["nodes"]["model.sample.users"].update(
        description="Users from the app.\n",
        columns={"user_id": {"name": "user_id", "description": "User key"}},
    )
    manifest["sources"]["source.sample.app_export.users"].update(
        description="Registered users.",
        source_description="App backend database.",
        columns={"id": {"name": "id", "description": "Source id"}},
    )
    _write(manifest_path, json.dumps(manifest))

    pm = _parser(
        repo, source_paths=_sources(repo), manifest_path=manifest_path
    ).parse_pm()

    source = _table(pm, "landing.users")
    assert source.description == "Registered users."
    assert pm.layers[source.layer_id].description == "App backend database."
    assert _table(pm, "raw.users").description == "Users from the app."
    columns = {column.nk: column for column in pm.columns.values()}
    assert columns["landing.users.id"].description == "Source id"
    assert columns["raw.users.user_id"].description == "User key"
    # a column the manifest does not describe keeps its YAML description
    assert columns["raw.users.note"].description == "Only in YAML."

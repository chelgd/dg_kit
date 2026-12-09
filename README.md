# Data Governance Kit (`dg_kit`)

`dg_kit` provides programmatic access to governance metadata across logical models,
physical models, and data catalogs. It is designed for CI checks, governance
automation, and metadata synchronization workflows.

## What it supports

- Parse physical metadata from dbt projects.
- Parse logical and business metadata from Oracle Data Modeler exports.
- Validate model consistency with YAML-driven convention rules.
- Export the logical model, physical model and business information to files (YAML).
- Synchronize a data catalog with a Notion data source.

## Requirements

- Python `>=3.10`

## Installation

Install the package in editable mode:

```bash
pip install -e .
```

Optional extras:

```bash
pip install -e ".[dbt]"
pip install -e ".[notion]"
```

If you use `uv`:

```bash
uv sync --group dev
```

## CLI usage

The package exposes a CLI entrypoint:

```bash
dg_kit [--config ./dg_kit.yml] [--log-level LEVEL] <command> [options]
```

Global options go before the command; `--config` defaults to `./dg_kit.yml`.

Supported commands:

- `test` validates LM/PM consistency and convention rules.
- `export` writes the logical model, physical model and business information to a file.
- `data-catalog sync` syncs the local model to the remote data catalog.
- `data-catalog pull` pulls the remote data catalog into a local checkpoint.

### Environment variables (for `data-catalog`)

The `data-catalog` commands need the `notion` extra and:

```bash
export NOTION_TOKEN=...
export DATA_CATALOG_ID=...
```

On PowerShell:

```powershell
$env:NOTION_TOKEN="..."
$env:DATA_CATALOG_ID="..."
```

### Example commands

```bash
dg_kit --config ./dg_kit.yml test --convention ./dg_kit.convention.yml
dg_kit export --format yaml --output ./model.yaml
dg_kit export -o -               # write to stdout
dg_kit data-catalog sync
dg_kit data-catalog pull
```

### Export

`dg_kit export` parses the configured `version` and writes it to one file,
`./dg_kit_export.<extension>` unless `--output` is given (`-` writes to stdout).
Available formats: `yaml`.

The models must pass the same validation as `dg_kit test`: export reads the
convention (`--convention`, default `./dg_kit.convention.yml`), logs every issue,
and writes nothing and exits with `1` when any issue has `error` severity or the
physical model cannot be built.

Use `--scope` to choose the sections to export. Every scope includes `metadata`.

| Scope | Exported sections |
| --- | --- |
| `logical` | Logical model |
| `logical-physical` | Logical and physical models |
| `physical` | Physical model |
| `full` (default) | Logical and physical models plus business information |

```bash
dg_kit export --scope logical -o ./logical.yaml
```

The scope only selects the sections written; validation always reads every
model. References into a section that is not exported are left out: a
`logical` export has no `pm_object_ids`, and only `full` exports carry
`responsible_party_ids` and `document_ids`.

The available sections are:

- `metadata`: `name`, `version`, `dg_kit_version`, `export_schema_version`.
- `logical_model`: `entities`, `attributes`, `identifiers`, `relations` and
  `dependencies` (an entity depends on an attribute of another entity it references).
- `physical_model`: `platform` (the dbt adapter, e.g. `clickhouse`), `layers`,
  `schemas`, `tables`, `columns` and `dependencies` (table on table).
- `business_information`: `teams`, `contacts`, `emails`, `urls`, `documents`.

A layer is an architecture tier (a dbt source, a models directory, or `dbt` for
seeds); a schema is the warehouse namespace that holds tables, which is a
database on ClickHouse. One layer can span several schemas: a layer lists them
in `schema_ids`, and tables and columns reference both through `layer_id` and
`schema_id`. A table's `nk` is `<schema>.<table>` and a column's is
`<schema>.<table>.<column>`; these are the values `pm_map` uses. Attribute and
identifier names are unique only within their entity, so their `nk` is
`<entity>.<name>`.

Layers, tables and columns have a `description` from the dbt YAML (empty when
none is given). A landing layer is a dbt source, so its description is the
source's: a description of the source system. With a manifest, descriptions are
taken from it, with `{{ doc() }}` blocks rendered.

A history table (for example an SCD2 `dim_*_hist`) has `history_of_table_id`,
the id of the current-state table it keeps the history of; it is `null` for
other tables. The pairs come from `physical_model.table_history`.

Every object appears once, with `id`, `nk` and `name`. References between objects
are ids in fields ending in `_id` or `_ids`; for example `pm_object_ids` lists the
tables and columns an entity, attribute or relation maps to. Lists are sorted by
`nk`, so exporting an unchanged model produces an identical file. Times are ISO
8601 in UTC. `export_schema_version` increases when the layout changes incompatibly.

```yaml
metadata:
  name: sample_project
  version: v1
  dg_kit_version: 0.1.10
  export_schema_version: 1
logical_model:
  entities:
  - id: 8e5c0f6b0a7d4c5e9b1f2a3c4d5e6f70
    nk: user
    name: user
    domain: IAM
    description: Registered user.
    source_systems: []
    responsible_party_ids:
    - 2b7e151628aed2a6abf7158809cf4f3c
    document_ids: []
    pm_object_ids:
    - 6bc1bee22e409f96e93d7e117393172a
    created_by: null
    created_time: null
  # attributes, identifiers, relations, dependencies
physical_model:
  platform: clickhouse
  layers:
  - id: ae2d8a571e03ac9c9eb76fac45af8e51
    nk: core
    name: core
    is_landing: false
    schema_ids:
    - 0d1b08c34858921bc7c662b228acb7ba
    description: ''
  schemas:
  - id: 0d1b08c34858921bc7c662b228acb7ba
    nk: core
    name: core
  tables:
  - id: 6bc1bee22e409f96e93d7e117393172a
    nk: core.dim_users_act
    name: dim_users_act
    layer_id: ae2d8a571e03ac9c9eb76fac45af8e51
    schema_id: 0d1b08c34858921bc7c662b228acb7ba
    history_of_table_id: null
    description: Current state of every user.
  # columns, dependencies
business_information:
  teams:
  - id: 2b7e151628aed2a6abf7158809cf4f3c
    nk: Data owners
    name: Data owners
    contact_ids: []
  # contacts, emails, urls, documents
```

To add a format, implement `ExportFormat` in `dg_kit.export.formats` and register
it in `EXPORT_FORMATS`.

## Configuration examples

`dg_kit.yml`:

```yaml
name: sample_project
version: v1
logical_model:
  path: ./metadata/odm_versions
physical_model:
  path: ./warehouse/dbt_project
  # Optional: dbt `sources` YAML kept outside models/ (files or directories).
  source_paths:
    - ./warehouse/sources
  # Optional: .gitignore-style patterns, relative to the dbt project.
  ignore:
    - models/legacy/
  # Optional: `dbt parse` output to read warehouse schemas from. Required when
  # the project overrides generate_schema_name.
  manifest_path: ./warehouse/dbt_project/target/manifest.json
  # Optional: history tables and the current-state tables they track, in the
  # same schema. `history` must match the whole table name; `current` names the
  # current table with the named groups of `history`.
  table_history:
    - history: "^dim_(?P<name>.+)_hist$"
      current: "dim_{name}_act"
data_catalog:
  dc_checkpoint_path: ./.artifacts
  row_property_mapping:
    id: ID
    title: Name
    type: Type
    domain: Domain
  section_name_mapping:
    description: Description
    pk_attributes_references: PK attributes
    attributes_references: Attributes
    relations_references: Relations
    linked_documents: Linked documents
    responsible_parties: Responsible parties
    pm_mapping_references: Physical mapping
    source_systems: Source systems
    parent_entity_reference: Parent entity
    data_type: Data type
    sensitivity_type: Sensitivity type
    source_entity_reference: Source entity
    target_entity_reference: Target entity
```

Relative paths are resolved from the directory `dg_kit` runs in.

`physical_model` options:

- `source_paths`: extra files or directories with dbt `sources` YAML that live
  outside `models/`, for example when a build step copies them into the project.
  Directories are searched recursively for `*.yml`. By default only
  `models/*.yml` is read for sources.
- `ignore`: patterns with `.gitignore` syntax (`**`, trailing `/`, `!`
  negation), matched against paths relative to the dbt project. Matching model,
  seed and source YAML and model SQL files are not parsed. Ignore a model's
  `.yml` and `.sql` together, e.g. with a directory pattern.
- `manifest_path` points to a dbt `manifest.json` generated for the warehouse
  target you want to export. By default, the parser looks for `manifest.json`
  in the project's configured `target-path` or `target/`.

Columns without `data_type` or `description` are parsed with empty values;
columns without `data_type` are reported as warnings.

`dg_kit.convention.yml`:

```yaml
lm_mapping_layers:
  - core
rules:
  lm_x_pm_consistency:
    severity: error
    description: Logical and physical mappings must stay consistent.
  allowed_dependencies:
    severity: warning
    description: Restrict cross-layer dependencies.
    rules:
      core: [stage, core]
  regex_by_layer:
    severity: warning
    description: Enforce table naming conventions.
    rules:
      core_tables:
        layer: core
        regex:
          string: "^core_[a-z0-9_]+$"
technical_fields:
  core:
    - created_at
    - updated_at
```

## Python API quick examples

Build physical model from dbt:

```python
from pathlib import Path
from dg_kit.integrations.dbt.parser import DBTParser

pm = DBTParser(
    Path("path/to/dbt_project"),
    version="v1",
    source_paths=[Path("path/to/sources")],  # optional
    ignore=["models/legacy/"],  # optional
).parse_pm()
print(pm.version, len(pm.tables))
```

Parse one ODM version from a versioned project directory:

```python
from pathlib import Path
from dg_kit.integrations.odm.parser import ODMVersionedProjectParser

parser = ODMVersionedProjectParser(Path("path/to/odm_versions"))
parser.parse_version("v1", pm)
lm = parser.get_model("v1")
print(lm.version, len(lm.entities))
```

## Development

Run local quality checks:

```bash
./scripts/ci.sh
```

Run tests:

```bash
pytest
```

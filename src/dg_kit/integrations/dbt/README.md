## dbt Integration

Parses a dbt project into a `PhysicalModel` with layers, schemas, tables, columns, and
dependencies.

This integration is useful for extracting governance metadata from dbt and feeding it into
CI checks, documentation, or data catalog syncs.

## Requirements
- A dbt project directory with `dbt_project.yml`
- A `models/` directory containing model `.yml` and `.sql` files
- `profiles.yml` in the project directory, or a dbt manifest (see below)

## Usage
```python
from dg_kit.integrations.dbt.parser import DBTParser

pm = DBTParser("path/to/dbt_project", "v1").parse_pm()

print(pm.platform, len(pm.layers), len(pm.schemas), len(pm.tables))
```

## What It Parses
- Sources defined in top-level `models/*.yml` and in `source_paths`
- Seeds documented in `seeds/*.yml`
- Models and columns from `models/<layer>/**/*.yml`, for each models directory configured in
  `dbt_project.yml`
- Dependencies from `ref()` and `source()` calls in `models/**/*.sql`, ignoring Jinja comments

Resources that dbt disables (`enabled: false`) are left out.

## Layers and schemas

A `Layer` is an architecture tier: a source name, a models directory, or `dbt` for all seeds.
Conventions are written per layer. A `Schema` is the warehouse namespace a table lives in (a
ClickHouse database). One layer can span several schemas; `PhysicalModel.schema_ids_by_layer_id`
lists them. Every `Table` and `Column` has a `layer_id` and a `schema_id`.

A table's natural key is `<schema>.<table>`. `ref()` resolves models and seeds by name and
`source()` by source and table name, regardless of the YAML file that documents them.
`PhysicalModel.platform` is the dbt adapter type, e.g. `clickhouse`.

## Descriptions

`Table.description` and `Column.description` come from the `description` of the source table,
seed or model and of its columns. `Layer.description` of a landing layer is the description of
its dbt source, that is of the source system; other layers have none. With `manifest_path`, the
parser reads descriptions from the manifest, where dbt has rendered `{{ doc() }}` blocks, and
falls back to the YAML text for anything the manifest does not describe. Surrounding whitespace
is removed.

## History tables

`table_history` pairs history tables with the current-state tables they track, such as an SCD2
`dim_users_hist` and its `dim_users_act`:

```python
DBTParser(
    "path/to/dbt_project",
    "v1",
    table_history=[{"history": "^dim_(?P<name>.+)_hist$", "current": "dim_{name}_act"}],
)
```

A table whose whole name matches `history` gets `history_of_table_id`, the id of the table named
by `current` in the same schema; a history table without that table stays unlinked.
`PhysicalModel.current_twin()` returns the current table of a history table, or the column with
the same name in it.

The convention treats such a pair as one object: logical model mappings to the current table
also cover the history table and its same-named columns, and the dependency between the two is
not checked against `allowed_dependencies`. Columns that exist only in the history table still
need a mapping or a `technical_fields` entry.

## Schema resolution

With `manifest_path`, schemas come from the manifest, as dbt resolved them. Generate it with
`dbt parse`, which does not connect to the warehouse, from the target you want to describe.
The parser never picks up `target/manifest.json` on its own.

Without a manifest, the parser applies dbt's built-in `generate_schema_name`: the target schema
from `profiles.yml`, or `<target schema>_<custom schema>` when `+schema` in `dbt_project.yml`,
`config.schema` in property YAML or a literal inline `config(schema=...)` sets one. Literal
values and `env_var()` expressions are supported.

The parser raises `PhysicalModelError` instead of guessing when:
- the project overrides `generate_schema_name` and no manifest is given,
- a schema is another Jinja expression and no manifest is given,
- a resource is missing from the manifest, which then needs regenerating,
- two resources resolve to the same `<schema>.<table>`,
- a source name equals a models directory name,
- a model `.sql` has no YAML.

The error lists every problem at once.

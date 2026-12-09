"""Dataclasses describing layers, schemas, tables, and columns.

A layer is an architecture tier, such as raw, core or datamart. A schema is the
physical namespace that holds tables: a ClickHouse database, or a schema on
platforms with one. A layer can span several schemas, and every table belongs to
exactly one layer and one schema.

A history table, such as an SCD2 ``dim_*_hist``, holds the same data as a
current-state table over time; ``Table.history_of_table_id`` points to that
current table.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Layer:
    id: str
    nk: str
    name: str
    is_landing: bool
    description: str = ""


@dataclass(frozen=True, slots=True)
class Schema:
    id: str
    nk: str
    name: str


@dataclass(frozen=True, slots=True)
class Table:
    id: str
    nk: str
    layer_id: str
    schema_id: str
    name: str
    history_of_table_id: str | None = None
    description: str = ""


@dataclass(frozen=True, slots=True)
class Column:
    id: str
    nk: str
    layer_id: str
    schema_id: str
    table_id: str
    name: str
    data_type: str
    description: str = ""

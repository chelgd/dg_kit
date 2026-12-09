"""Containers for warehouse-oriented physical model metadata."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Dict, List

from dg_kit.base import add_value_to_indexed_list
from dg_kit.base.dataclasses.physical_model import (
    Table,
    Column,
    Layer,
    Schema,
)


class PhysicalModelError(ValueError):
    """The physical model cannot be built from its source metadata."""


_PLACEHOLDER = re.compile(r"{(\w+)}")


@dataclass(frozen=True)
class TableHistoryRule:
    """Pairs history tables with their current-state tables by name.

    :param history: Pattern a history table name must match in full.
    :type history: re.Pattern
    :param current: Name of the current table in the same schema, with
        ``{group}`` placeholders for the named groups of ``history``.
    :type current: str
    """

    history: re.Pattern
    current: str

    @classmethod
    def from_config(cls, entries: Iterable[dict] | None) -> list[TableHistoryRule]:
        """Build rules from the ``physical_model.table_history`` config list.

        :param entries: Mappings with ``history`` and ``current`` keys.
        :type entries: Iterable[dict] | None
        :returns: The rules, in config order.
        :rtype: list[TableHistoryRule]
        :raises TypeError: When ``entries`` is a single mapping, not a list.
        :raises PhysicalModelError: When an entry is malformed.
        """
        if entries is None:
            return []
        if isinstance(entries, (dict, str)):
            raise TypeError("table_history must be a list of rules, not a single rule")

        rules = []
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"history", "current"}:
                raise PhysicalModelError(
                    f"table_history entry {entry!r} must have exactly the keys "
                    "'history' and 'current'."
                )
            try:
                history = re.compile(entry["history"])
            except re.error as error:
                raise PhysicalModelError(
                    f"table_history pattern {entry['history']!r} is not a valid "
                    f"regular expression: {error}"
                ) from error
            current = str(entry["current"])
            unknown = set(_PLACEHOLDER.findall(current)) - set(history.groupindex)
            if unknown:
                raise PhysicalModelError(
                    f"table_history name {current!r} uses {sorted(unknown)}, which "
                    f"are not named groups of {entry['history']!r}."
                )
            rules.append(cls(history, current))
        return rules

    def current_name(self, table_name: str) -> str | None:
        """Return the current table name for a history table name, if it matches."""
        match = self.history.fullmatch(table_name)
        if match is None:
            return None
        return self.current.format(**match.groupdict())


class PhysicalModel:
    def __init__(self, version, platform: str | None = None):
        self.version = version
        self.platform = platform
        self.layers: Dict[str, Layer] = {}
        self.schemas: Dict[str, Schema] = {}
        self.tables: Dict[str, Table] = {}
        self.columns: Dict[str, Column] = {}
        self.dependencies: Dict[str, List[str]] = {}
        self.schema_ids_by_layer_id: Dict[str, List[str]] = {}
        self.all_units_by_id: Dict[str, Layer | Schema | Table | Column] = {}
        self._columns_by_table_and_name: Dict[tuple[str, str], Column] = {}

    def register_layer(self, layer: Layer):
        self.layers[layer.id] = layer
        self.all_units_by_id[layer.id] = layer

    def register_schema(self, schema: Schema) -> None:
        self.schemas[schema.id] = schema
        self.all_units_by_id[schema.id] = schema

    def register_table(self, table: Table) -> None:
        self.tables[table.id] = table
        self.all_units_by_id[table.id] = table
        schema_ids = self.schema_ids_by_layer_id.setdefault(table.layer_id, [])
        if table.schema_id not in schema_ids:
            schema_ids.append(table.schema_id)

    def replace_table(self, table: Table) -> None:
        """Replace a registered table with an updated copy of itself.

        :param table: Table with the id of a registered table.
        :type table: Table
        """
        self.tables[table.id] = table
        self.all_units_by_id[table.id] = table

    def register_column(self, column: Column) -> None:
        self.columns[column.id] = column
        self.all_units_by_id[column.id] = column
        self._columns_by_table_and_name[column.table_id, column.name] = column

    def register_dependency(self, dependent: Table, dependency: Table) -> None:
        add_value_to_indexed_list(self.dependencies, dependent.id, dependency.id)

    def link_table_history(self, rules: Iterable[TableHistoryRule]) -> None:
        """Set ``history_of_table_id`` on history tables.

        A table is the history of the table in the same schema named by the
        first rule whose pattern it matches. A history table without that
        current table stays unlinked.

        :param rules: Rules from :meth:`TableHistoryRule.from_config`.
        :type rules: Iterable[TableHistoryRule]
        """
        rules = list(rules)
        tables_by_schema_and_name = {
            (table.schema_id, table.name): table for table in self.tables.values()
        }
        for table in list(self.tables.values()):
            for rule in rules:
                current_name = rule.current_name(table.name)
                if current_name is None:
                    continue
                current = tables_by_schema_and_name.get((table.schema_id, current_name))
                if current is not None and current.id != table.id:
                    self.replace_table(replace(table, history_of_table_id=current.id))
                    break

    def current_twin(self, unit: Table | Column) -> Table | Column | None:
        """Return the current-state counterpart of a history table or column.

        :param unit: A table, or a column, of a history table.
        :type unit: Table | Column
        :returns: The current table, or its column with the same name; ``None``
            when ``unit`` is not part of a history table or has no counterpart.
        :rtype: Table | Column | None
        """
        if isinstance(unit, Table):
            if unit.history_of_table_id is None:
                return None
            return self.tables.get(unit.history_of_table_id)
        table = self.tables[unit.table_id]
        if table.history_of_table_id is None:
            return None
        return self._columns_by_table_and_name.get(
            (table.history_of_table_id, unit.name)
        )


class PhysicalModelsDatabase:
    def __init__(self):
        self.physical_models: Dict[str, PhysicalModel] = {}

    def register_physical_model(self, physical_model: PhysicalModel) -> None:
        self.physical_models[physical_model.version] = physical_model

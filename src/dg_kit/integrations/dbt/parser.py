"""Parsers for dbt projects.

This module reads dbt metadata and SQL models to construct physical model
objects and dependency graphs.

Every source, seed and model becomes a table in a layer and a schema. The layer
of a source is its source name, the layer of a model is the models directory
configured in ``dbt_project.yml``, and all seeds share the ``dbt`` layer. The
schema is the warehouse schema the table lives in, so a table's natural key is
``<schema>.<table>``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pathspec
import yaml

from dg_kit.base.dataclasses import id_generator
from dg_kit.base.physical_model import (
    PhysicalModel,
    PhysicalModelError,
    TableHistoryRule,
)
from dg_kit.base.dataclasses.physical_model import Table, Column, Layer, Schema
from dg_kit.integrations.dbt.schema import (
    DBTSchemaResolver,
    UnresolvedSchema,
    strip_jinja_comments,
)


SEED_LAYER_NAME = "dbt"
"""Layer of all seeds."""

_REF_RE = re.compile(
    r"""ref\(\s*(['"])(?P<first>[^'"]+)\1\s*(?:,\s*(['"])(?P<second>[^'"]+)\3\s*)?\)""",
    re.IGNORECASE,
)
_SOURCE_RE = re.compile(
    r"""source\(\s*(['"])(?P<source_name>[^'"]+)\1\s*,\s*(['"])(?P<table_name>[^'"]+)\3\s*\)""",
    re.IGNORECASE,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _TableDefinition:
    kind: str
    layer: str
    name: str
    schema: str | None
    columns: list[dict] | None
    yml_path: Path
    description: str = ""
    # For sources: the description of the source, i.e. of the source system.
    layer_description: str = ""

    @property
    def is_landing(self) -> bool:
        return self.kind == "source"

    @property
    def key(self) -> tuple[str, str]:
        """The resource key used by the schema resolver."""
        if self.kind == "source":
            return self.kind, f"{self.layer}.{self.name}"
        return self.kind, self.name

    @property
    def label(self) -> str:
        if self.kind == "source":
            return f"source {self.layer}.{self.name}"
        return f"{self.kind} {self.name}"


class DBTPhysicalModel(PhysicalModel):
    def __init__(self, version: str, platform: str | None = None):
        super().__init__(version, platform)
        self.all_tables_by_nk: dict[str, Table] = {}
        # Models and seeds by dbt name: the namespace of ref().
        self.all_dbt_tables_by_model: dict[str, Table] = {}
        # Source tables by (source name, table name): the namespace of source().
        self.all_dbt_tables_by_source: dict[tuple[str, str], Table] = {}

    def replace_table(self, table: Table) -> None:
        super().replace_table(table)
        for index in (
            self.all_tables_by_nk,
            self.all_dbt_tables_by_model,
            self.all_dbt_tables_by_source,
        ):
            for key, indexed in index.items():
                if indexed.id == table.id:
                    index[key] = table


class DBTParser:
    """Build a physical model from a dbt project.

    :param dbt_project_path: dbt project directory containing ``dbt_project.yml``.
    :type dbt_project_path: Path
    :param version: Physical model version label.
    :type version: str
    :param source_paths: Extra files or directories with dbt ``sources`` YAML kept
        outside ``models/``. Directories are searched recursively for ``*.yml``.
    :type source_paths: Iterable[Path | str] | None
    :param ignore: ``.gitignore``-style patterns relative to the dbt project
        directory. Matching YAML, SQL and macro files are not parsed.
    :type ignore: Iterable[str] | None
    :param manifest_path: dbt manifest (``dbt parse`` output) to read schemas
        from. Required when the project overrides ``generate_schema_name``;
        without it, dbt's built-in naming rule and ``profiles.yml`` are used.
    :type manifest_path: Path | str | None
    :param table_history: Rules pairing history tables with their current-state
        tables, as ``{"history": <regex>, "current": <name>}`` mappings; see
        :class:`~dg_kit.base.physical_model.TableHistoryRule`.
    :type table_history: Iterable[dict] | None
    :raises PhysicalModelError: When schemas cannot be resolved; see
        :class:`~dg_kit.integrations.dbt.schema.DBTSchemaResolver`; or when
        ``table_history`` is malformed.
    """

    def __init__(
        self,
        dbt_project_path: Path,
        version: str,
        source_paths: Iterable[Path | str] | None = None,
        ignore: Iterable[str] | None = None,
        *,
        manifest_path: Path | str | None = None,
        table_history: Iterable[dict] | None = None,
    ):
        if not isinstance(dbt_project_path, Path):
            dbt_project_path = Path(dbt_project_path)
        if not dbt_project_path.is_dir():
            raise ValueError(
                f"dbt_project_path must be a valid dbt project directory, got: {dbt_project_path}"
            )

        self.dbt_project_path = dbt_project_path
        self.models_path = self.dbt_project_path / "models"
        self.seeds_path = self.dbt_project_path / "seeds"

        if not self.models_path.is_dir():
            raise FileNotFoundError(
                f"Expected 'models' folder in dbt project, but not found: {str(self.models_path)}"
            )

        self.dbt_project_yml_path = self.dbt_project_path / "dbt_project.yml"

        if not self.dbt_project_yml_path.is_file():
            raise FileNotFoundError(
                f"Expected 'dbt_project.yml' config in dbt project, but not found: {str(self.dbt_project_yml_path)}"
            )

        if isinstance(source_paths, (str, Path)):
            raise TypeError("source_paths must be a list of paths, not a single path")
        if isinstance(ignore, str):
            raise TypeError("ignore must be a list of patterns, not a single string")

        self.source_paths = [Path(source_path) for source_path in source_paths or ()]
        for source_path in self.source_paths:
            if not source_path.exists():
                raise FileNotFoundError(f"dbt source path not found: {source_path}")

        self.ignore_spec = pathspec.GitIgnoreSpec.from_lines(ignore or ())
        self.table_history = TableHistoryRule.from_config(table_history)

        dbt_project_raw_yml = self.dbt_project_yml_path.read_text(encoding="utf-8")
        self.dbt_project_conf = yaml.safe_load(dbt_project_raw_yml) or {}
        self.project_name = self.dbt_project_conf.get("name")
        self._schemas = DBTSchemaResolver(
            self.dbt_project_path,
            self.dbt_project_conf,
            manifest_path,
            is_ignored=self._is_ignored,
        )

        self.PM = DBTPhysicalModel(version, platform=self._schemas.platform)

        self._errors: list[str] = []
        self._conflicting_layers: set[str] = set()
        self._table_origins: dict[str, str] = {}
        self._documented_models: set[str] = set()
        self._sql_texts: dict[Path, str] = {}

    def _is_ignored(self, path: Path) -> bool:
        """Return whether a file inside the dbt project matches an ignore pattern.

        :param path: File path under the dbt project directory.
        :type path: Path
        :returns: ``True`` when the file must not be parsed.
        :rtype: bool
        """
        try:
            relative_path = path.relative_to(self.dbt_project_path)
        except ValueError:
            return False
        return self.ignore_spec.match_file(relative_path.as_posix())

    def _files(self, folder: Path, pattern: str, recursive: bool = True) -> list[Path]:
        """Return the files in ``folder`` matching ``pattern``, without ignored ones.

        :param folder: Directory to search. A missing directory yields no files.
        :type folder: Path
        :param pattern: Glob pattern, e.g. ``*.yml``.
        :type pattern: str
        :param recursive: Whether to search subdirectories.
        :type recursive: bool
        :returns: Sorted file paths.
        :rtype: list[Path]
        """
        found = folder.rglob(pattern) if recursive else folder.glob(pattern)
        return sorted(path for path in found if not self._is_ignored(path))

    def _sql(self, path: Path) -> str:
        """Return the text of a model SQL file, reading each file once."""
        if path not in self._sql_texts:
            self._sql_texts[path] = path.read_text(encoding="utf-8")
        return self._sql_texts[path]

    def _source_yml_files(self) -> list[Path]:
        """Return source YAML files: ``models/*.yml`` followed by ``source_paths``.

        :returns: File paths to parse as dbt source definitions.
        :rtype: list[Path]
        """
        files = self._files(self.models_path, "*.yml", recursive=False)
        for source_path in self.source_paths:
            if source_path.is_dir():
                files.extend(self._files(source_path, "*.yml"))
            elif not self._is_ignored(source_path):
                files.append(source_path)
        return files

    def _resolve(
        self, label: str, yml_path: Path, resolve: Callable[[], str]
    ) -> str | None:
        """Return a resolved schema, or record why it cannot be resolved."""
        try:
            return resolve()
        except UnresolvedSchema as reason:
            self._errors.append(f"{yml_path}: {label}: cannot resolve schema: {reason}")
            return None

    def _source_definitions(self) -> Iterator[_TableDefinition]:
        for yml_path in self._source_yml_files():
            doc = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
            sources = doc.get("sources") or []
            if not isinstance(sources, list):
                continue

            for source in sources:
                for table in source.get("tables") or []:
                    name = str(table["name"]).strip()
                    if not self._schemas.source_enabled(source, table):
                        logger.debug(
                            f"{yml_path}: source {source['name']}.{name} is disabled"
                        )
                        continue
                    schema = self._resolve(
                        f"source {source['name']}.{name}",
                        yml_path,
                        lambda: self._schemas.source_schema(source, name),
                    )
                    yield _TableDefinition(
                        "source",
                        source["name"],
                        name,
                        schema,
                        table.get("columns"),
                        yml_path,
                        description=self._schemas.description(
                            ("source", f"{source['name']}.{name}"),
                            table.get("description"),
                        ),
                        layer_description=self._schemas.description(
                            ("source system", source["name"]),
                            source.get("description"),
                        ),
                    )

    def _resource_definitions(
        self,
        kind: str,
        layer: str,
        root: Path,
        yml_files: Iterable[Path],
        resource_paths: dict[str, Path],
    ) -> Iterator[_TableDefinition]:
        for yml_path in yml_files:
            doc = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
            for resource in doc.get(f"{kind}s") or []:
                name = str(resource["name"]).strip()
                if kind == "model":
                    self._documented_models.add(name)
                resource_path = resource_paths.get(name)
                directories = (resource_path or yml_path).parent.relative_to(root).parts
                sql = (
                    self._sql(resource_path)
                    if kind == "model" and resource_path is not None
                    else None
                )
                if not self._schemas.resource_enabled(
                    kind, resource, directories, sql=sql
                ):
                    logger.debug(f"{yml_path}: {kind} {name} is disabled")
                    continue
                schema = self._resolve(
                    f"{kind} {name}",
                    yml_path,
                    lambda: self._schemas.resource_schema(
                        kind, resource, directories, sql=sql
                    ),
                )
                yield _TableDefinition(
                    kind,
                    layer,
                    name,
                    schema,
                    resource.get("columns"),
                    yml_path,
                    description=self._schemas.description(
                        (kind, name), resource.get("description")
                    ),
                )

    def _layer(self, definition: _TableDefinition) -> Layer | None:
        """Return the layer of a definition, registering it on first use."""
        layer_id = id_generator("layer", definition.layer)
        layer = self.PM.layers.get(layer_id)
        if layer is None:
            layer = Layer(
                id=layer_id,
                nk=definition.layer,
                name=definition.layer,
                is_landing=definition.is_landing,
                description=definition.layer_description,
            )
            self.PM.register_layer(layer)
        elif layer.is_landing != definition.is_landing:
            if definition.layer not in self._conflicting_layers:
                self._conflicting_layers.add(definition.layer)
                self._errors.append(
                    f"Layer {definition.layer!r} is both a dbt source and a models "
                    "or seeds layer. Rename the source or the models directory."
                )
            return None
        return layer

    def _schema(self, name: str) -> Schema:
        """Return the schema called ``name``, registering it on first use."""
        schema_id = id_generator("schema", name)
        schema = self.PM.schemas.get(schema_id)
        if schema is None:
            schema = Schema(id=schema_id, nk=name, name=name)
            self.PM.register_schema(schema)
        return schema

    def _register(self, definitions: Iterable[_TableDefinition]) -> None:
        for definition in definitions:
            if definition.schema is None:
                continue  # already reported
            layer = self._layer(definition)
            if layer is None:
                continue
            schema = self._schema(definition.schema)

            table_nk = f"{schema.name}.{definition.name}"
            origin = f"{definition.label} in {definition.yml_path}"
            if table_nk in self.PM.all_tables_by_nk:
                self._errors.append(
                    f"{origin} resolves to table {table_nk}, which "
                    f"{self._table_origins[table_nk]} already defines."
                )
                continue

            table = Table(
                id=id_generator("table", schema.name, definition.name),
                nk=table_nk,
                layer_id=layer.id,
                schema_id=schema.id,
                name=definition.name,
                description=definition.description,
            )
            self.PM.register_table(table)
            self.PM.all_tables_by_nk[table_nk] = table
            self._table_origins[table_nk] = origin
            if definition.is_landing:
                self.PM.all_dbt_tables_by_source[definition.layer, definition.name] = (
                    table
                )
            else:
                self.PM.all_dbt_tables_by_model[definition.name] = table
            self._register_columns(table, schema, definition)

    def _register_columns(
        self, table: Table, schema: Schema, definition: _TableDefinition
    ) -> None:
        """Register the columns of a table described in YAML.

        Missing ``data_type`` and ``description`` are stored as empty strings.
        Columns without ``data_type`` are reported as a warning.

        :param table: Table owning the columns.
        :type table: Table
        :param schema: Schema of the table.
        :type schema: Schema
        :param definition: The table's definition, with its YAML columns.
        :type definition: _TableDefinition
        """
        missing_data_type = []
        yml_path = definition.yml_path

        for column in definition.columns or []:
            column_name = str(column["name"]).strip()
            data_type = column.get("data_type")
            if data_type is None:
                missing_data_type.append(column_name)

            col_obj = Column(
                id=id_generator("column", schema.name, table.name, column_name),
                nk=f"{table.nk}.{column_name}",
                layer_id=table.layer_id,
                schema_id=table.schema_id,
                table_id=table.id,
                name=column_name,
                data_type="" if data_type is None else str(data_type),
                description=self._schemas.description(
                    (*definition.key, column_name), column.get("description")
                ),
            )

            if col_obj.id not in self.PM.all_units_by_id:
                self.PM.register_column(col_obj)

        if missing_data_type:
            logger.warning(
                f"{yml_path}: {table.nk} has columns without data_type: "
                f"{', '.join(missing_data_type)}"
            )

    def _model_layer_names(self) -> list[str]:
        """Return the models directories configured in ``dbt_project.yml``."""
        models = self.dbt_project_conf.get("models") or {}
        project_models = (
            models.get(self.project_name) if isinstance(models, dict) else None
        )
        if not isinstance(project_models, dict):
            return []
        return [name for name in project_models if not name.startswith("+")]

    def _parse_model_sql(self, model_name: str, model_sql_path: Path) -> None:
        """Register the dependencies of a model on the tables it reads.

        ``ref()`` resolves models and seeds by name, ``source()`` resolves source
        tables by source and table name.
        """
        dependent = self.PM.all_dbt_tables_by_model.get(model_name)
        if dependent is None:
            if model_name not in self._documented_models:
                self._errors.append(
                    f"{model_sql_path}: no model YAML documents {model_name}. "
                    "Document the model, or ignore its .yml and .sql together."
                )
            return

        text = strip_jinja_comments(self._sql(model_sql_path))

        for m in _REF_RE.finditer(text):
            package, name = (
                (m["first"], m["second"]) if m["second"] else (None, m["first"])
            )
            table_obj = None
            if package is None or package == self.project_name:
                table_obj = self.PM.all_dbt_tables_by_model.get(name)

            if table_obj is not None:
                self.PM.register_dependency(dependent, table_obj)
            else:
                logger.warning(
                    f"Could not resolve ref to table '{name}' in {str(model_sql_path)}. This may lead to missing dependencies in the physical model."
                )

        for m in _SOURCE_RE.finditer(text):
            table_obj = self.PM.all_dbt_tables_by_source.get(
                (m["source_name"], m["table_name"])
            )
            if table_obj is not None:
                self.PM.register_dependency(dependent, table_obj)

    def parse_pm(self) -> PhysicalModel:
        """Parse the project into a physical model.

        :returns: The physical model.
        :rtype: PhysicalModel
        Resources that dbt disables are left out.

        :raises PhysicalModelError: Listing every resource whose schema cannot be
            resolved, every table defined twice and every undocumented model.
        """
        self._register(self._source_definitions())

        csv_paths = {path.stem: path for path in self._files(self.seeds_path, "*.csv")}
        self._register(
            self._resource_definitions(
                "seed",
                SEED_LAYER_NAME,
                self.seeds_path,
                self._files(self.seeds_path, "*.yml", recursive=False),
                csv_paths,
            )
        )

        model_sql_files: list[Path] = []
        for layer_name in self._model_layer_names():
            layer_folder_path = self.models_path / layer_name
            sql_files = self._files(layer_folder_path, "*.sql")
            model_sql_files.extend(sql_files)
            self._register(
                self._resource_definitions(
                    "model",
                    layer_name,
                    self.models_path,
                    self._files(layer_folder_path, "*.yml"),
                    {path.stem: path for path in sql_files},
                )
            )

        # Resolve SQL dependencies after registering all tables.
        for sql_path in model_sql_files:
            self._parse_model_sql(sql_path.stem, sql_path)

        self.PM.link_table_history(self.table_history)

        if self._errors:
            raise PhysicalModelError(
                "Cannot build the physical model from the dbt project:\n"
                + "\n".join(f"  - {error}" for error in self._errors)
            )
        return self.PM

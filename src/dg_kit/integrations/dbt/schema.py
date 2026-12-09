"""Resolve the warehouse schema of dbt resources.

With a dbt manifest, schemas come from the manifest: dbt has already applied the
project configuration and ``generate_schema_name``. Without one, dg_kit applies
dbt's built-in naming rule to ``dbt_project.yml``, property YAML, inline
``config()`` calls and the target schema in ``profiles.yml``. A project that
overrides ``generate_schema_name`` needs a manifest, because dg_kit cannot run
its macro.
"""

from __future__ import annotations

import ast
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml

from dg_kit.base.physical_model import PhysicalModelError


MANIFEST_HINT = (
    "Generate a manifest with `dbt parse` and set physical_model.manifest_path."
)

_ENV_VAR = re.compile(
    r"""{{\s*env_var\(\s*(['"])(?P<name>\w+)\1\s*"""
    r"""(?:,\s*(['"])(?P<default>.*?)\3\s*)?\)\s*}}"""
)
_JINJA_COMMENT = re.compile(r"{#.*?#}", re.DOTALL)
_SCHEMA_MACRO = re.compile(r"{%-?\s*macro\s+generate_schema_name\s*\(")
_INLINE_CONFIG = re.compile(
    r"{[{%]-?\s*(?:do\s+)?config\s*\((.*?)\)\s*-?[}%]}", re.DOTALL
)
_SCHEMA_ARGUMENT = re.compile(r"(?:^|,)\s*schema\s*=")


class UnresolvedSchema(Exception):
    """The schema of one dbt resource cannot be determined."""


def strip_jinja_comments(text: str) -> str:
    """Remove ``{# ... #}`` comments from Jinja text.

    :param text: SQL or macro source.
    :type text: str
    :returns: The text without Jinja comments.
    :rtype: str
    """
    return _JINJA_COMMENT.sub("", text)


def _schema_value(value: object) -> str | None:
    """Resolve a literal schema or a simple dbt ``env_var`` expression.

    :returns: The schema name, or ``None`` when ``value`` is empty or another
        Jinja expression.
    """
    if not isinstance(value, str):
        return None
    value = value.strip()
    match = _ENV_VAR.fullmatch(value)
    if match:
        return os.environ.get(match["name"], match["default"])
    if any(marker in value for marker in ("{{", "{%", "{#")):
        return None
    return value or None


_EXPRESSION = object()
"""An inline config value that is not a literal."""

_JINJA_LITERALS = {"true": True, "false": False, "none": None}


def _literal(node: ast.expr) -> object:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and node.id.lower() in _JINJA_LITERALS:
        return _JINJA_LITERALS[node.id.lower()]
    return _EXPRESSION


def _inline_config(sql: str) -> dict[str, object]:
    """Return the ``schema`` and ``enabled`` values set by inline ``config()`` calls.

    :param sql: Model SQL.
    :type sql: str
    :returns: Literal values, or ``_EXPRESSION`` for values dg_kit cannot evaluate.
    :rtype: dict[str, object]
    """
    values: dict[str, object] = {}
    for arguments in _INLINE_CONFIG.findall(strip_jinja_comments(sql)):
        try:
            call = ast.parse(f"config({arguments})", mode="eval").body
        except SyntaxError:
            if _SCHEMA_ARGUMENT.search(arguments):
                values["schema"] = _EXPRESSION
            continue
        for keyword in call.keywords:
            if keyword.arg is None:
                if "schema" in ast.unparse(keyword.value):
                    values["schema"] = _EXPRESSION
            elif keyword.arg in ("schema", "enabled"):
                values[keyword.arg] = _literal(keyword.value)
    return values


def _is_disabled(value: object) -> bool:
    """Whether an ``enabled`` setting is a literal false."""
    if isinstance(value, str):
        return value.strip().lower() == "false"
    return value is False


def _find_schema_macro(
    project_path: Path, project: dict, is_ignored: Callable[[Path], bool]
) -> Path | None:
    """Return the project file that overrides ``generate_schema_name``, if any."""
    for directory in project.get("macro-paths") or ["macros"]:
        root = project_path / directory
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.sql")):
            if is_ignored(path):
                continue
            text = strip_jinja_comments(path.read_text(encoding="utf-8"))
            if _SCHEMA_MACRO.search(text):
                return path
    return None


def _read_profile(project_path: Path, project: dict) -> tuple[str | None, str]:
    """Return the platform and target schema of the project's dbt profile.

    :raises PhysicalModelError: When the target schema cannot be determined.
    """
    path = project_path / "profiles.yml"
    if not path.is_file():
        raise PhysicalModelError(
            f"dbt profiles.yml not found in {project_path}; dg_kit reads the target "
            f"schema from it. Add it, or {MANIFEST_HINT[0].lower()}{MANIFEST_HINT[1:]}"
        )
    profiles = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    profile_name = project.get("profile") or project.get("name")
    profile = profiles.get(profile_name) or {}
    target = _schema_value(profile.get("target", "default"))
    output = (profile.get("outputs") or {}).get(target)
    if not isinstance(output, dict):
        raise PhysicalModelError(
            f"{path}: profile {profile_name!r} has no output for target {target!r}."
        )
    schema = _schema_value(output.get("schema"))
    if schema is None:
        raise PhysicalModelError(
            f"{path}: the schema of target {target!r} is missing or an expression "
            f"dg_kit cannot evaluate. {MANIFEST_HINT}"
        )
    return output.get("type"), schema


def _text(value: object) -> str:
    """Return a description as text without surrounding whitespace."""
    return str(value).strip() if value else ""


@dataclass(frozen=True)
class _Manifest:
    """What dg_kit reads from a dbt manifest.

    Resources are keyed by ``(resource type, name)``, where a source table's name
    is ``<source>.<table>``. ``descriptions`` also has ``(resource type, name,
    column)`` keys for columns and ``("source system", <source>)`` keys for
    sources.
    """

    schemas: dict[tuple[str, str], str]
    disabled: set[tuple[str, str]]
    descriptions: dict[tuple[str, ...], str]
    adapter_type: str | None


def _read_manifest(path: Path, project_name: str | None) -> _Manifest:
    """Read resource schemas and rendered descriptions from a dbt manifest.

    :raises PhysicalModelError: When the manifest is missing, invalid or belongs
        to another project.
    """
    if not path.is_file():
        raise PhysicalModelError(f"dbt manifest not found: {path}. {MANIFEST_HINT}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise PhysicalModelError(
            f"dbt manifest {path} is not valid JSON ({error}). "
            "Regenerate it with `dbt parse`."
        ) from error
    if not isinstance(manifest, dict):
        raise PhysicalModelError(f"dbt manifest {path} is not a JSON object.")

    metadata = manifest.get("metadata") or {}
    manifest_project = metadata.get("project_name")
    if project_name and manifest_project and manifest_project != project_name:
        raise PhysicalModelError(
            f"dbt manifest {path} belongs to project {manifest_project!r}, "
            f"not {project_name!r}."
        )

    def key(node: dict) -> tuple[str, str] | None:
        kind = node.get("resource_type")
        if kind not in ("model", "seed", "source"):
            return None
        if node.get("package_name") != project_name:
            return None
        if kind == "source":
            return kind, f"{node['source_name']}.{node['name']}"
        return kind, node["name"]

    schemas = {}
    descriptions: dict[tuple[str, ...], str] = {}
    for section in ("nodes", "sources"):
        for node in (manifest.get(section) or {}).values():
            node_key = key(node)
            if node_key is None or not node.get("schema"):
                continue
            version = node.get("version")
            if version is not None and version != node.get("latest_version"):
                continue
            schemas[node_key] = node["schema"]
            # dbt has rendered {{ doc() }} blocks in these descriptions.
            descriptions[node_key] = _text(node.get("description"))
            for column_name, column in (node.get("columns") or {}).items():
                descriptions[(*node_key, str(column_name).strip())] = _text(
                    (column or {}).get("description")
                )
            if node_key[0] == "source":
                descriptions["source system", node["source_name"]] = _text(
                    node.get("source_description")
                )

    disabled = {
        node_key
        for nodes in (manifest.get("disabled") or {}).values()
        for node in nodes
        if (node_key := key(node)) is not None
    }
    return _Manifest(schemas, disabled, descriptions, metadata.get("adapter_type"))


class DBTSchemaResolver:
    """Determine the warehouse schema of each dbt source, seed and model.

    :param project_path: dbt project directory.
    :type project_path: Path
    :param project: Parsed ``dbt_project.yml``.
    :type project: dict
    :param manifest_path: dbt manifest to read schemas from, or ``None`` to apply
        dbt's built-in naming rule.
    :type manifest_path: Path | str | None
    :param is_ignored: Whether a project file must not be read.
    :type is_ignored: Callable[[Path], bool]
    :raises PhysicalModelError: When the manifest is unusable, or when no manifest
        is given and the project overrides ``generate_schema_name`` or its target
        schema cannot be determined.
    """

    def __init__(
        self,
        project_path: Path,
        project: dict,
        manifest_path: Path | str | None,
        *,
        is_ignored: Callable[[Path], bool] = lambda path: False,
    ) -> None:
        self._project = project
        self._project_name = project.get("name")
        self._manifest_path = None if manifest_path is None else Path(manifest_path)
        self._manifest_schemas: dict[tuple[str, str], str] = {}
        self._disabled: set[tuple[str, str]] = set()
        self._descriptions: dict[tuple[str, ...], str] = {}
        self._target_schema: str | None = None

        if self._manifest_path is not None:
            manifest = _read_manifest(self._manifest_path, self._project_name)
            self._manifest_schemas = manifest.schemas
            self._disabled = manifest.disabled
            self._descriptions = manifest.descriptions
            self.platform = manifest.adapter_type
            return

        macro_path = _find_schema_macro(project_path, project, is_ignored)
        if macro_path is not None:
            raise PhysicalModelError(
                f"{macro_path} overrides generate_schema_name, which dg_kit cannot "
                f"evaluate. {MANIFEST_HINT}"
            )
        self.platform, self._target_schema = _read_profile(project_path, project)

    def description(self, key: tuple[str, ...], text: object) -> str:
        """Return the description of a resource, column or source.

        :param key: ``(resource type, name)``, ``(resource type, name, column)``
            or ``("source system", <source>)``; a source table's name is
            ``<source>.<table>``.
        :type key: tuple[str, ...]
        :param text: The ``description`` from YAML.
        :type text: object
        :returns: The manifest's description, in which dbt has rendered
            ``{{ doc() }}`` blocks, or else ``text``; without surrounding
            whitespace.
        :rtype: str
        """
        if key in self._descriptions:
            return self._descriptions[key]
        return _text(text)

    def _from_manifest(self, kind: str, name: str) -> str:
        schema = self._manifest_schemas.get((kind, name))
        if schema is not None:
            return schema
        raise UnresolvedSchema(
            f"it is not in the manifest {self._manifest_path}. "
            "Regenerate the manifest with `dbt parse`."
        )

    def source_enabled(self, source: dict, table: dict) -> bool:
        """Return whether dbt includes a source table.

        :param source: The source entry from YAML.
        :type source: dict
        :param table: The table entry of ``source``.
        :type table: dict
        """
        source_name, table_name = source["name"], str(table["name"]).strip()
        if self._manifest_path is not None:
            return ("source", f"{source_name}.{table_name}") not in self._disabled
        settings = [
            self._project_setting("source", (source_name, table_name), "+enabled"),
            (source.get("config") or {}).get("enabled"),
            (table.get("config") or {}).get("enabled"),
        ]
        return not any(_is_disabled(value) for value in settings)

    def resource_enabled(
        self,
        kind: str,
        resource: dict,
        directories: tuple[str, ...],
        *,
        sql: str | None = None,
    ) -> bool:
        """Return whether dbt includes a seed or model.

        Arguments are those of :meth:`resource_schema`.
        """
        name = resource["name"].strip()
        if self._manifest_path is not None:
            return (kind, name) not in self._disabled
        settings = [
            self._project_setting(kind, (*directories, name), "+enabled"),
            (resource.get("config") or {}).get("enabled"),
            resource.get("enabled"),
            _inline_config(sql).get("enabled") if sql is not None else None,
        ]
        return not any(_is_disabled(value) for value in settings)

    def source_schema(self, source: dict, table_name: str) -> str:
        """Return the schema of a source table.

        :raises UnresolvedSchema: When the schema cannot be determined.
        """
        if self._manifest_path is not None:
            return self._from_manifest("source", f"{source['name']}.{table_name}")
        configured = source.get("schema") or source["name"]
        schema = _schema_value(configured)
        if schema is None:
            raise UnresolvedSchema(
                f"its schema {configured!r} is an expression dg_kit cannot evaluate. "
                + MANIFEST_HINT
            )
        return schema

    def resource_schema(
        self,
        kind: str,
        resource: dict,
        directories: tuple[str, ...],
        *,
        sql: str | None = None,
    ) -> str:
        """Return the schema of a seed or model.

        :param kind: ``seed`` or ``model``.
        :type kind: str
        :param resource: The resource entry from property YAML.
        :type resource: dict
        :param directories: Directories from the resource root to the resource.
        :type directories: tuple[str, ...]
        :param sql: Model SQL, scanned for an inline ``config(schema=...)``.
        :type sql: str | None
        :raises UnresolvedSchema: When the schema cannot be determined.
        """
        name = resource["name"].strip()
        if self._manifest_path is not None:
            return self._from_manifest(kind, name)

        # Precedence: inline config(), property YAML, then dbt_project.yml.
        inline = _inline_config(sql) if sql is not None else {}
        if "schema" in inline:
            custom = inline["schema"]
            if not isinstance(custom, str) and custom is not None:
                raise UnresolvedSchema(
                    "its config() call sets schema with an expression dg_kit "
                    "cannot evaluate. " + MANIFEST_HINT
                )
        else:
            custom = (resource.get("config") or {}).get(
                "schema", self._project_setting(kind, (*directories, name), "+schema")
            )
        if custom is None:
            return self._target_schema
        schema = _schema_value(custom)
        if schema is None:
            raise UnresolvedSchema(
                f"its schema {custom!r} is an expression dg_kit cannot evaluate. "
                + MANIFEST_HINT
            )
        # dbt's built-in generate_schema_name
        return f"{self._target_schema}_{schema}"

    def _project_setting(self, kind: str, path: tuple[str, ...], key: str) -> object:
        """Return the most specific ``dbt_project.yml`` setting for a resource.

        :param kind: ``source``, ``seed`` or ``model``.
        :type kind: str
        :param path: Path below the project name: directories and resource name,
            or source and table name.
        :type path: tuple[str, ...]
        :param key: Setting, e.g. ``+schema``.
        :type key: str
        """
        settings = self._project.get(f"{kind}s") or {}
        value = settings.get(key) if isinstance(settings, dict) else None
        for part in (self._project_name, *path):
            settings = settings.get(part) if isinstance(settings, dict) else None
            if not isinstance(settings, dict):
                break
            value = settings.get(key, value)
        return value

"""Format-independent snapshot of governance metadata for export.

The snapshot is a tree of plain ``dict``, ``list``, ``str``, ``int``, ``bool``
and ``None`` values, so every export format can serialize it without knowing
dg_kit classes. Each object appears once, in its own section, with ``id``,
``nk`` and ``name``; references between objects are ids (fields ending in
``_id`` or ``_ids``). Sections are sorted by ``nk`` so exports of the same model
are identical and diff cleanly. References into a section that is not exported
are left out.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Iterable, Mapping

from dg_kit import __version__
from dg_kit.base.business_information import BusinessInformation
from dg_kit.base.dataclasses.logical_model import Attribute, Entity, Relation
from dg_kit.base.logical_model import LogicalModel
from dg_kit.base.physical_model import PhysicalModel

EXPORT_SCHEMA_VERSION = 1
"""Version of the snapshot layout; increase it on incompatible changes."""


def _plain(value: Any) -> Any:
    """Convert a value to plain built-in types.

    :param value: Scalar, enum, datetime or sequence from a model object.
    :type value: Any
    :returns: Equivalent value made of built-in types only.
    :rtype: Any
    """
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, str):
        return str(value)
    return value


def _ids(objects: Iterable[Any]) -> list[str]:
    """Return the ids of referenced objects in their original order."""
    return [obj.id for obj in objects]


def _sorted(objects: Iterable[Any]) -> list[Any]:
    """Return objects sorted by natural key, then id."""
    return sorted(objects, key=lambda obj: (obj.nk or "", obj.id))


def _nk(units_by_id: Mapping[str, Any], unit_id: str) -> str:
    """Return the natural key of a unit, or its id when it is unknown."""
    unit = units_by_id.get(unit_id)
    return unit.nk if unit is not None else unit_id


def _record(obj: Any, **fields: Any) -> dict[str, Any]:
    """Build an exported object: ``id``, ``nk`` and ``name`` first, then ``fields``."""
    record = {"id": obj.id, "nk": obj.nk, "name": obj.name}
    record.update({key: _plain(value) for key, value in fields.items()})
    return record


def _edges(
    dependencies: Mapping[str, Iterable[str]],
    units_by_id: Mapping[str, Any],
    keys: tuple[str, str],
) -> list[dict[str, str]]:
    """Flatten an adjacency mapping into sorted, de-duplicated edge records."""
    pairs = {
        (source_id, target_id)
        for source_id, target_ids in dependencies.items()
        for target_id in target_ids
    }
    ordered = sorted(
        pairs,
        key=lambda pair: (_nk(units_by_id, pair[0]), _nk(units_by_id, pair[1])),
    )
    return [
        {keys[0]: source_id, keys[1]: target_id} for source_id, target_id in ordered
    ]


def _physical_model(pm: PhysicalModel) -> dict[str, Any]:
    def layer_schema_ids(layer_id: str) -> list[str]:
        schemas = [
            pm.schemas[schema_id]
            for schema_id in pm.schema_ids_by_layer_id.get(layer_id, [])
        ]
        return _ids(_sorted(schemas))

    return {
        "platform": pm.platform,
        "layers": [
            _record(
                layer,
                is_landing=layer.is_landing,
                schema_ids=layer_schema_ids(layer.id),
                description=layer.description,
            )
            for layer in _sorted(pm.layers.values())
        ],
        "schemas": [_record(schema) for schema in _sorted(pm.schemas.values())],
        "tables": [
            _record(
                table,
                layer_id=table.layer_id,
                schema_id=table.schema_id,
                history_of_table_id=table.history_of_table_id,
                description=table.description,
            )
            for table in _sorted(pm.tables.values())
        ],
        "columns": [
            _record(
                column,
                table_id=column.table_id,
                layer_id=column.layer_id,
                schema_id=column.schema_id,
                data_type=column.data_type,
                description=column.description,
            )
            for column in _sorted(pm.columns.values())
        ],
        "dependencies": _edges(
            pm.dependencies,
            pm.all_units_by_id,
            ("dependent_table_id", "dependency_table_id"),
        ),
    }


def _logical_model(
    lm: LogicalModel, *, include_physical: bool, include_business: bool
) -> dict[str, Any]:
    def references(unit: Entity | Attribute | Relation) -> dict[str, list[str]]:
        # References into a section that is not exported are left out, so an
        # absent field never reads as "no references".
        fields = {}
        if include_business:
            fields["responsible_party_ids"] = _ids(unit.responsible_parties)
            fields["document_ids"] = _ids(unit.documents)
        if include_physical:
            fields["pm_object_ids"] = _ids(unit.pm_map)
        return fields

    identifiers = [
        identifier
        for entity_identifiers in lm.identifiers_by_entity_id.values()
        for identifier in entity_identifiers
    ]

    return {
        "entities": [
            _record(
                entity,
                domain=entity.domain,
                description=entity.description,
                source_systems=entity.source_systems,
                **references(entity),
                created_by=entity.created_by,
                created_time=entity.created_time,
            )
            for entity in _sorted(lm.entities.values())
        ],
        "attributes": [
            _record(
                attribute,
                entity_id=attribute.entity_id,
                domain=attribute.domain,
                description=attribute.description,
                data_type=attribute.data_type,
                sensitivity_type=attribute.sensitivity_type,
                source_systems=attribute.source_systems,
                **references(attribute),
                created_by=attribute.created_by,
                created_time=attribute.created_time,
            )
            for attribute in _sorted(lm.attributes.values())
        ],
        "identifiers": [
            _record(
                identifier,
                entity_id=identifier.entity_id,
                is_pk=identifier.is_pk,
                attribute_ids=_ids(identifier.attributes),
            )
            for identifier in _sorted(identifiers)
        ],
        "relations": [
            _record(
                relation,
                source_entity_id=relation.source_entity_id,
                target_entity_id=relation.target_entity_id,
                domain=relation.domain,
                description=relation.description,
                optional_source=relation.optional_source,
                optional_target=relation.optional_target,
                source_cardinality=relation.source_cardinality,
                target_cardinality=relation.target_cardinality,
                source_systems=relation.source_systems,
                **references(relation),
                created_by=relation.created_by,
                created_time=relation.created_time,
            )
            for relation in _sorted(lm.relations.values())
        ],
        # An entity depends on an attribute of another entity it references.
        "dependencies": _edges(
            lm.dependencies, lm.all_units_by_id, ("entity_id", "attribute_id")
        ),
    }


def _business_information(bi: BusinessInformation) -> dict[str, Any]:
    return {
        "teams": [
            _record(team, contact_ids=_ids(team.contacts))
            for team in _sorted(bi.teams.values())
        ],
        "contacts": [
            _record(contact, email_ids=_ids(contact.emails), url_ids=_ids(contact.urls))
            for contact in _sorted(bi.contacts.values())
        ],
        "emails": [
            _record(email, email_address=email.email_address)
            for email in _sorted(bi.emails.values())
        ],
        "urls": [_record(url, url=url.url) for url in _sorted(bi.urls.values())],
        "documents": [
            _record(document, reference=document.reference)
            for document in _sorted(bi.documents.values())
        ],
    }


def build_snapshot(
    name: str,
    version: str,
    pm: PhysicalModel | None,
    lm: LogicalModel | None,
    bi: BusinessInformation | None,
) -> dict[str, Any]:
    """Build the export snapshot of one model version.

    :param name: Project name from the configuration.
    :type name: str
    :param version: Model version from the configuration.
    :type version: str
    :param pm: Physical model, or ``None`` to omit the section.
    :type pm: PhysicalModel | None
    :param lm: Logical model, or ``None`` to omit the section.
    :type lm: LogicalModel | None
    :param bi: Business information, or ``None`` to omit the section.
    :type bi: BusinessInformation | None
    :returns: Snapshot with ``metadata`` and the supplied model sections.
    :rtype: dict[str, Any]
    """
    snapshot: dict[str, Any] = {
        "metadata": {
            "name": _plain(name),
            "version": _plain(version),
            "dg_kit_version": __version__,
            "export_schema_version": EXPORT_SCHEMA_VERSION,
        },
    }
    if lm is not None:
        snapshot["logical_model"] = _logical_model(
            lm, include_physical=pm is not None, include_business=bi is not None
        )
    if pm is not None:
        snapshot["physical_model"] = _physical_model(pm)
    if bi is not None:
        snapshot["business_information"] = _business_information(bi)
    return snapshot

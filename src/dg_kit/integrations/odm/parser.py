"""Parsers for ODM project exports.

This module converts ODM XML content into logical, physical, and business
information models used by ``dg_kit``.
"""

from datetime import datetime, timezone
from pathlib import Path
import xml.etree.ElementTree as ET

from typing import Optional, Dict, Tuple, List

from dg_kit.base.logical_model import LogicalModelsDatabase
from dg_kit.base.business_information import BusinessInformationDatabase

from dg_kit.base.dataclasses import id_generator
from dg_kit.base.enums import ConventionRuleSeverity

from dg_kit.base.physical_model import PhysicalModel
from dg_kit.base.dataclasses.physical_model import (
    Table,
    Column,
)
from dg_kit.base.logical_model import LogicalModel
from dg_kit.base.dataclasses.logical_model import (
    EntityIdentifier,
    Entity,
    Attribute,
    Relation,
)
from dg_kit.base.dataclasses.convention import (
    ConventionBreach,
)

from dg_kit.base.business_information import BusinessInformation
from dg_kit.base.dataclasses.business_information import (
    Contact,
    Team,
    Email,
    Url,
    Document,
)


from dg_kit.integrations.odm.attr_types import ODMAttributeTypesMapping


class ODMLogicalModel(LogicalModel):
    def __init__(self, version: str):
        super().__init__(version)
        self.all_lm_units_by_odm_id: dict[str, Entity | Attribute | Relation] = {}
        self.odm_refered_atrs_by_uuid: dict[str, str] = {}


class ODMBusinessInformation(BusinessInformation):
    def __init__(self, version: str):
        super().__init__(version)
        self.all_bi_units_by_odm_id: dict[
            str, Contact | Team | Email | Url | Document
        ] = {}


class ODMParser:
    def __init__(self, odm_project_path: Path, PM: PhysicalModel):
        if not isinstance(odm_project_path, Path):
            odm_project_path = Path(odm_project_path)
        if not odm_project_path.is_file() and not odm_project_path.name.endswith(
            ".dmd"
        ):
            raise ValueError(
                f"odm_project_path must be a valid Oracle Data Modeler project (.dmd) file, got: {odm_project_path}"
            )

        self.odm_project_path = odm_project_path

        self.model_name = self.odm_project_path.stem
        self.model_assets_path = self.odm_project_path.parent / self.model_name

        if not self.model_assets_path.is_dir():
            raise FileNotFoundError(
                f"Expected project folder named '{self.model_name}' next to {self.model_name}.dmd, "
                f"but assets folder {self.model_assets_path} not found. "
                "ODM project is corrupted!"
            )

        self.logical_model_path = self.model_assets_path / "logical"
        self.entites_path = self.logical_model_path / "entity"
        self.relations_path = self.logical_model_path / "relation"

        self.business_information_path = self.model_assets_path / "businessinfo"
        self.contacts_path = self.business_information_path / "contact"
        self.documents_path = self.business_information_path / "document"
        self.emails_path = self.business_information_path / "email"
        self.urls_path = self.business_information_path / "url"
        self.parties_path = self.business_information_path / "party"

        self.issues = []

        self.LM = ODMLogicalModel(self.model_name)
        self.BI = ODMBusinessInformation(self.model_name)

        self.PM = PM
        self.all_pm_objects_by_nk: Dict[str, Table | Column] = {}
        for table_obj in PM.tables.values():
            self.all_pm_objects_by_nk[table_obj.nk] = table_obj

        for column_obj in PM.columns.values():
            self.all_pm_objects_by_nk[column_obj.nk] = column_obj

    def _parse_responsible_parties(
        self, elem: ET.Element
    ) -> Optional[Tuple[Team, ...]]:
        parties = tuple(
            [
                self.BI.all_bi_units_by_odm_id[p.text]
                for p in elem.findall("./responsibleParties/party")
            ]
        )
        return parties or tuple()

    def _parse_documents(self, elem: ET.Element) -> Optional[Tuple[Document, ...]]:
        docs_elem = elem.find("./documents")

        if docs_elem is None:
            return tuple()

        documents_ids = docs_elem.attrib.get("usedDucuments").split(" ")
        documents = tuple(
            [
                self.BI.all_bi_units_by_odm_id[document_id]
                for document_id in documents_ids
            ]
        )

        return documents

    def _parse_dt_utc(self, s: Optional[str]) -> Optional[datetime]:
        if not s:
            return None
        # Example: "2025-12-15 12:01:55 UTC"
        s = s.strip()
        if s.endswith(" UTC"):
            s = s[:-4]
        try:
            return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            return None

    def _parse_bool(self, text: Optional[str]) -> Optional[bool]:
        if text is None:
            return None
        t = text.strip().lower()
        if t == "true":
            return True
        if t == "false":
            return False
        return None

    def _parse_dynamic_properties(self, elem: ET.Element) -> dict[str, str]:
        """
        Parse Oracle Data Modeler <propertyMap><property name="..." value="..."/></propertyMap>
        and return a flat dict {name: value}.

        Works for both Entity and Attribute XML elements.
        - Ignores empty/missing names
        - Keeps empty values as "" (so you can distinguish "present but blank")
        - If duplicate names exist, the last one wins (matches typical override behavior)
        """
        props: dict[str, str] = {}

        prop_map = elem.find("./propertyMap")
        if prop_map is None:
            return props

        for p in prop_map.findall("./property"):
            name = (p.attrib.get("name") or "").strip()
            if not name:
                continue
            value = p.attrib.get("value") or ""
            props[name] = value

        return props

    def _parse_pm_map_str(self, pm_map_str):
        pm_map_list = pm_map_str.split(",") if pm_map_str else list()

        pm_objects_list = []

        if pm_map_list:
            for nk in pm_map_list:
                if nk in self.all_pm_objects_by_nk:
                    pm_objects_list.append(self.all_pm_objects_by_nk[nk])
                else:
                    self.issues.append(
                        ConventionBreach(
                            severity=ConventionRuleSeverity.WARNING,
                            message=f"Wrong pm_map in Logical Model. There is no {nk} in Physical Model.",
                        )
                    )

        return tuple(pm_objects_list)

    def parse_bi(self) -> BusinessInformation:
        # Documents
        for seg in sorted(self.documents_path.iterdir()):
            for document_xml in sorted(seg.iterdir()):
                xml_root = ET.parse(document_xml).getroot()

                document_dynamic_props = self._parse_dynamic_properties(xml_root)

                document = Document(
                    id=id_generator(xml_root.attrib["name"]),
                    nk=xml_root.attrib["name"],
                    name=xml_root.attrib["name"],
                    reference=document_dynamic_props.get("reference"),
                )

                self.BI.register_document(document)
                self.BI.all_bi_units_by_odm_id[xml_root.attrib["id"]] = document

        # Emails
        for seg in sorted(self.emails_path.iterdir()):
            for email_xml in sorted(seg.iterdir()):
                xml_root = ET.parse(email_xml).getroot()

                email = Email(
                    id=id_generator(xml_root.attrib["name"]),
                    nk=xml_root.attrib["name"],
                    name=xml_root.attrib["name"],
                    email_address=xml_root.findtext("emailAddress"),
                )

                self.BI.register_email(email)
                self.BI.all_bi_units_by_odm_id[xml_root.attrib["id"]] = email

        # URLs
        for seg in sorted(self.urls_path.iterdir()):
            for url_xml in sorted(seg.iterdir()):
                xml_root = ET.parse(url_xml).getroot()

                url = Url(
                    id=id_generator(xml_root.attrib["name"]),
                    nk=xml_root.attrib["name"],
                    name=xml_root.attrib["name"],
                    url=xml_root.findtext("url"),
                )

                self.BI.register_url(url)
                self.BI.all_bi_units_by_odm_id[xml_root.attrib["id"]] = url

        # Contacts
        for seg in sorted(self.contacts_path.iterdir()):
            for contact_xml in sorted(seg.iterdir()):
                xml_root = ET.parse(contact_xml).getroot()

                emails = tuple(
                    [
                        self.BI.all_bi_units_by_odm_id[p.text]
                        for p in xml_root.findall("./emails/email")
                    ]
                )
                urls = tuple(
                    [
                        self.BI.all_bi_units_by_odm_id[p.text]
                        for p in xml_root.findall("./urls/urls")
                    ]
                )

                contact = Contact(
                    id=id_generator(xml_root.attrib["name"]),
                    nk=xml_root.attrib["name"],
                    name=xml_root.attrib["name"],
                    emails=emails if emails else tuple(),
                    urls=urls if urls else tuple(),
                )

                self.BI.register_contact(contact)
                self.BI.all_bi_units_by_odm_id[xml_root.attrib["id"]] = contact

        # Parties
        for seg in sorted(self.parties_path.iterdir()):
            for party_xml in sorted(seg.iterdir()):
                xml_root = ET.parse(party_xml).getroot()

                contacts = tuple(
                    [
                        self.BI.all_bi_units_by_odm_id[p.text]
                        for p in xml_root.findall("./contacts/contact")
                    ]
                )

                team = Team(
                    id=id_generator(xml_root.attrib["name"]),
                    nk=xml_root.attrib["name"],
                    name=xml_root.attrib["name"],
                    contacts=contacts,
                )

                self.BI.register_team(team)
                self.BI.all_bi_units_by_odm_id[xml_root.attrib["id"]] = team

        return self.BI

    def parse_lm(self) -> LogicalModel:
        dependencies_by_entity_id = {}
        identifier_xml_by_entity_id = {}
        for seg in sorted(self.entites_path.iterdir()):
            for entity_xml in sorted(seg.iterdir()):
                xml_root = ET.parse(entity_xml).getroot()

                entity_dynamic_props = self._parse_dynamic_properties(xml_root)

                entity_responsible_parties = tuple(
                    self._parse_responsible_parties(xml_root)
                )

                entity_domain = entity_dynamic_props.get("domain")

                entity_pm_map_str = entity_dynamic_props.get("pm_map")
                entity_pm_map_tuple = self._parse_pm_map_str(entity_pm_map_str)

                entity_source_systems_str = entity_dynamic_props.get("source_systems")
                entity_source_systems_tuple = (
                    entity_source_systems_str.split(",")
                    if entity_source_systems_str
                    else tuple()
                )

                entity = Entity(
                    id=id_generator(xml_root.attrib["name"]),
                    nk=xml_root.attrib["name"],
                    name=xml_root.attrib["name"],
                    description=xml_root.findtext("comment")
                    if xml_root.findtext("comment")
                    else "",
                    responsible_parties=entity_responsible_parties,
                    documents=self._parse_documents(xml_root),
                    pm_map=entity_pm_map_tuple,
                    domain=entity_domain,
                    source_systems=entity_source_systems_tuple,
                    created_by=None,
                    created_time=None,
                )

                self.LM.register_entity(entity)
                self.LM.all_lm_units_by_odm_id[xml_root.attrib["id"]] = entity

                entity_attributes_xml = xml_root.findall("./attributes/Attribute")
                for attr_xml in entity_attributes_xml:
                    attribute_dynamic_props = self._parse_dynamic_properties(attr_xml)
                    attribute_responsible_parties = (
                        tuple(self._parse_responsible_parties(attr_xml))
                        or entity_responsible_parties
                    )

                    referenced_attribute_odm_id = attr_xml.findtext(
                        "./referedAttribute"
                    )
                    if referenced_attribute_odm_id:
                        if entity.id in dependencies_by_entity_id:
                            dependencies_by_entity_id[entity.id].append(
                                referenced_attribute_odm_id
                            )
                        else:
                            dependencies_by_entity_id[entity.id] = [
                                referenced_attribute_odm_id
                            ]
                        self.LM.odm_refered_atrs_by_uuid[attr_xml.attrib["id"]] = (
                            referenced_attribute_odm_id
                        )
                        continue

                    attr_pm_map_str = attribute_dynamic_props.get("pm_map")
                    attr_pm_map_tuple = self._parse_pm_map_str(attr_pm_map_str)

                    attr_source_systems_str = attribute_dynamic_props.get(
                        "source_systems"
                    )
                    attr_source_systems_tuple = (
                        tuple(attr_source_systems_str.split(","))
                        if attr_source_systems_str
                        else tuple()
                    )

                    # Attribute names are unique only within their entity.
                    attribute_name = attr_xml.attrib.get("name", "")
                    attribute = Attribute(
                        id=id_generator("attribute", entity.name, attribute_name),
                        nk=f"{entity.name}.{attribute_name}",
                        entity_id=entity.id,
                        name=attribute_name,
                        data_type=ODMAttributeTypesMapping.get(
                            attr_xml.findtext("./logicalDatatype"),
                            "type missing in mapping",
                        ),
                        sensitivity_type=(
                            attr_xml.findtext("./sensitiveType") or "Not sensitive"
                        ),
                        description=(attr_xml.findtext("./comment") or ""),
                        documents=self._parse_documents(attr_xml),
                        pm_map=attr_pm_map_tuple,
                        domain=attribute_dynamic_props.get("domain", entity_domain),
                        source_systems=attr_source_systems_tuple,
                        responsible_parties=attribute_responsible_parties,
                        created_by=attr_xml.findtext("./createdBy") or None,
                        created_time=self._parse_dt_utc(
                            attr_xml.findtext("./createdTime") or ""
                        ),
                    )

                    self.LM.register_attribute(attribute)
                    self.LM.all_lm_units_by_odm_id[attr_xml.attrib["id"]] = attribute

                for ident_xml in xml_root.findall("./identifiers/identifier"):
                    if entity.id in identifier_xml_by_entity_id:
                        identifier_xml_by_entity_id[entity.id].append(ident_xml)
                    else:
                        identifier_xml_by_entity_id[entity.id] = [ident_xml]

        for seg in sorted(self.relations_path.iterdir()):
            for relation_xml in sorted(seg.iterdir()):
                xml_root = ET.parse(relation_xml).getroot()

                relation_dynamic_props = self._parse_dynamic_properties(xml_root)

                relation_responsible_parties = tuple(
                    self._parse_responsible_parties(xml_root)
                )

                relation_pm_map_str = relation_dynamic_props.get("pm_map")
                relation_pm_map_tuple = self._parse_pm_map_str(relation_pm_map_str)

                relation_dynamic_props_str = relation_dynamic_props.get(
                    "source_systems"
                )
                relation_dynamic_props_tuple = (
                    relation_dynamic_props_str.split(",")
                    if relation_dynamic_props_str
                    else tuple()
                )

                relation = Relation(
                    id=id_generator(xml_root.attrib["name"]),
                    nk=xml_root.attrib["name"],
                    source_entity_id=self.LM.all_lm_units_by_odm_id[
                        xml_root.findtext("sourceEntity")
                    ].id,
                    target_entity_id=self.LM.all_lm_units_by_odm_id[
                        xml_root.findtext("targetEntity")
                    ].id,
                    name=xml_root.attrib["name"],
                    domain=relation_dynamic_props.get("domain"),
                    description=xml_root.findtext("comment")
                    if xml_root.findtext("comment") is not None
                    else "",
                    pm_map=relation_pm_map_tuple,
                    source_systems=relation_dynamic_props_tuple,
                    responsible_parties=relation_responsible_parties,
                    documents=self._parse_documents(xml_root),
                    optional_source=self._parse_bool(
                        xml_root.findtext("optionalSource")
                    ),
                    optional_target=self._parse_bool(
                        xml_root.findtext("optionalTarget")
                    ),
                    source_cardinality=xml_root.findtext("sourceCardinality"),
                    target_cardinality=xml_root.findtext("targetCardinalityString"),
                    created_by=None,
                    created_time=None,
                )

                self.LM.register_relation(relation)
                self.LM.all_lm_units_by_odm_id[xml_root.attrib["id"]] = relation

        for (
            dependent_entity_id,
            list_of_referenced_attributes,
        ) in dependencies_by_entity_id.items():
            for attribute_odm_id in list_of_referenced_attributes:
                self.LM.register_dependency(
                    self.LM.all_units_by_id[dependent_entity_id],
                    self.LM.all_units_by_id[
                        self.LM.all_lm_units_by_odm_id[attribute_odm_id].id
                    ],
                )

        for (
            entity_id,
            list_of_identifier_xml,
        ) in identifier_xml_by_entity_id.items():
            entity_name = self.LM.entities[entity_id].name
            for ident_xml in list_of_identifier_xml:
                name = ident_xml.attrib.get("name") or ""
                pk_txt = ident_xml.findtext("./pk")
                is_pk = pk_txt == "true"

                used_attributes = []

                for attr_elem in ident_xml.findall("./usedAttributes/attributeRef"):
                    if attr_elem.text in self.LM.odm_refered_atrs_by_uuid:
                        used_attr_id = self.LM.odm_refered_atrs_by_uuid[attr_elem.text]
                        used_attributes.append(
                            self.LM.all_lm_units_by_odm_id[used_attr_id]
                        )
                    else:
                        used_attributes.append(
                            self.LM.all_lm_units_by_odm_id[attr_elem.text]
                        )
                # Identifier names are unique only within their entity.
                entity_identifier = EntityIdentifier(
                    id=id_generator("identifier", entity_name, name),
                    nk=f"{entity_name}.{name}",
                    name=name,
                    is_pk=is_pk,
                    entity_id=entity_id,
                    attributes=used_attributes,
                )

                self.LM.register_identifier(entity_identifier)

        return self.LM


class ODMVersionedProjectParser:
    def __init__(self, odm_project_path: Path):
        if not isinstance(odm_project_path, Path):
            odm_project_path = Path(odm_project_path)
        if not odm_project_path.is_dir():
            raise ValueError(
                f"odm_historical_projects_path must be a valid directory, got: {odm_project_path}"
            )

        self.odm_project_path = odm_project_path

        self.odm_versions_paths = []
        dmd_files = list(self.odm_project_path.glob("*.dmd"))
        if dmd_files:
            for dmd_file in dmd_files:
                self.odm_versions_paths.append(dmd_file)

        self.LMDatabse = LogicalModelsDatabase()
        self.BIDatabase = BusinessInformationDatabase()
        self.parsing_issues: Dict[str, List[ConventionBreach]] = {}

    def parse_version(self, version: str, PM: PhysicalModel) -> None:
        odm_version_path = None
        for path in self.odm_versions_paths:
            if version in str(path):
                odm_version_path = path
                break

        if not odm_version_path:
            raise ValueError(f"Version {version} not found in ODM project paths.")

        parser = ODMParser(odm_version_path, PM)

        bi = parser.parse_bi()
        self.BIDatabase.register_business_information(bi)

        lm = parser.parse_lm()
        self.LMDatabse.register_logical_model(lm)

        self.parsing_issues[version] = parser.issues

    def get_model(self, version: str) -> LogicalModel:
        return self.LMDatabse.logical_models[version]

    def get_bi(self, version: str) -> BusinessInformation:
        return self.BIDatabase.business_information[version]

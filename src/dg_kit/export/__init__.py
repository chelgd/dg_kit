"""Export governance metadata to files (``dg_kit export``).

:mod:`dg_kit.export.snapshot` turns the models into a format-independent
snapshot; :mod:`dg_kit.export.formats` serializes it.
"""

DEFAULT_EXPORT_SCOPE = "full"
EXPORT_SCOPES = {
    "logical": ("logical_model",),
    "logical-physical": ("logical_model", "physical_model"),
    "physical": ("physical_model",),
    "full": ("logical_model", "physical_model", "business_information"),
}

"""Export formats that serialize a snapshot (see :mod:`dg_kit.export.snapshot`).

To add a format, subclass :class:`ExportFormat` and register an instance in
:data:`EXPORT_FORMATS`; the ``dg_kit export --format`` choices come from it.
"""

from __future__ import annotations

import sys
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import yaml


class ExportFormat(ABC):
    """Serialize a snapshot to a file or to stdout."""

    #: Value of ``dg_kit export --format``.
    name: str
    #: File extension of the default output file, without the dot.
    extension: str

    @abstractmethod
    def write(self, snapshot: dict[str, Any], destination: Path | None) -> None:
        """Write ``snapshot`` to ``destination``.

        :param snapshot: Snapshot built by :func:`dg_kit.export.snapshot.build_snapshot`.
        :type snapshot: dict[str, Any]
        :param destination: Output file, or ``None`` for stdout.
        :type destination: Path | None
        """


class _YamlDumper(yaml.SafeDumper):
    """Safe YAML dumper that writes multi-line strings as literal blocks."""


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_YamlDumper.add_representer(str, _represent_str)


class YamlExportFormat(ExportFormat):
    """YAML (UTF-8, LF line endings, keys in snapshot order)."""

    name = "yaml"
    extension = "yaml"

    def dumps(self, snapshot: dict[str, Any]) -> str:
        """Return ``snapshot`` as a YAML document.

        :param snapshot: Snapshot to serialize.
        :type snapshot: dict[str, Any]
        :returns: YAML text.
        :rtype: str
        """
        return yaml.dump(
            snapshot,
            Dumper=_YamlDumper,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
            width=4096,
        )

    def write(self, snapshot: dict[str, Any], destination: Path | None) -> None:
        text = self.dumps(snapshot)

        if destination is None:
            # Write UTF-8 bytes: the console or pipe encoding may not cover the text.
            sys.stdout.flush()
            sys.stdout.buffer.write(text.encode("utf-8"))
            sys.stdout.flush()
            return

        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)


EXPORT_FORMATS: dict[str, ExportFormat] = {
    export_format.name: export_format for export_format in (YamlExportFormat(),)
}
"""Available export formats by name."""

"""Reference schemas and property classification for MnMS input validation.

This module describes the fields the preprocessor knows about. Unknown fields
are intentionally not renamed or assigned a strict type: they are reported as
information for an implementation or data-review decision.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal


Severity = Literal["ERROR", "WARNING", "INFO"]
PropertyKind = Literal["required", "recognized_optional", "deprecated"]


@dataclass(frozen=True)
class PropertyRule:
    """Validation metadata for one known CSV or JSON property."""

    name: str
    kind: PropertyKind
    expected_type: str
    description: str


DEMAND_COLUMNS: dict[str, PropertyRule] = {
    "ID": PropertyRule("ID", "required", "non-empty text or integer", "Unique user/record identifier."),
    "DEPARTURE": PropertyRule("DEPARTURE", "required", "HH:MM:SS or HH:MM:SS.ffffff", "User departure time."),
    "ORIGIN": PropertyRule("ORIGIN", "required", "node id or two finite numbers", "User origin."),
    "DESTINATION": PropertyRule("DESTINATION", "required", "node id or two finite numbers", "User destination."),
    "MOBILITY SERVICES": PropertyRule("MOBILITY SERVICES", "recognized_optional", "space-separated service names", "Available mobility services."),
    "MOBILITY SERVICES GRAPH": PropertyRule("MOBILITY SERVICES GRAPH", "recognized_optional", "identifier", "Mobility-services event graph identifier."),
    "PATH_NODES": PropertyRule("PATH_NODES", "recognized_optional", "space-separated node IDs", "Forced-path nodes."),
    "PATH_LINKS": PropertyRule("PATH_LINKS", "recognized_optional", "space-separated link IDs", "Forced-path links."),
    "CHOSEN SERVICES": PropertyRule("CHOSEN SERVICES", "recognized_optional", "space-separated service:value pairs", "Services chosen for a forced path."),
    "PATH": PropertyRule("PATH", "deprecated", "space-separated node IDs", "Deprecated former forced-path column."),
}

FORCED_PATH_COLUMNS = ("PATH_NODES", "PATH_LINKS", "CHOSEN SERVICES")
REQUIRED_DEMAND_COLUMNS = ("ID", "DEPARTURE", "ORIGIN", "DESTINATION")


NETWORK_REQUIRED_PROPERTIES: dict[str, tuple[str, ...]] = {
    "ROADS": ("NODES", "SECTIONS", "STOPS", "ZONES"),
}

NETWORK_OPTIONAL_PROPERTIES = ("LAYERS", "TRANSIT")

ODLAYER_REQUIRED_PROPERTIES = ("ORIGINS", "DESTINATIONS")

NETWORK_PROPERTY_RULES: dict[str, dict[str, PropertyRule]] = {
    "ROOT": {
        "ROADS": PropertyRule("ROADS", "required", "object", "Physical road network."),
        "LAYERS": PropertyRule("LAYERS", "required", "array of objects", "Mobility-service layers."),
        "TRANSIT": PropertyRule("TRANSIT", "recognized_optional", "array of objects", "Inter-layer transit links."),
    },
    "ROADS": {
        "NODES": PropertyRule("NODES", "required", "object", "Road nodes keyed by identifier."),
        "SECTIONS": PropertyRule("SECTIONS", "required", "object", "Road sections keyed by identifier."),
        "STOPS": PropertyRule("STOPS", "required", "object", "Public-transport stops keyed by identifier."),
        "ZONES": PropertyRule("ZONES", "required", "object", "Reservoir or analysis zones keyed by identifier."),
    },
    "NODE": {
        "id": PropertyRule("id", "required", "text", "Node identifier."),
        "position": PropertyRule("position", "required", "array of two finite numbers", "Node coordinates."),
    },
    "SECTION": {
        "id": PropertyRule("id", "required", "text", "Section identifier."),
        "upstream": PropertyRule("upstream", "required", "text", "Upstream node identifier."),
        "downstream": PropertyRule("downstream", "required", "text", "Downstream node identifier."),
        "length": PropertyRule("length", "required", "finite non-negative number", "Section length."),
    },
    "STOP": {
        "id": PropertyRule("id", "required", "text", "Stop identifier."),
        "section": PropertyRule("section", "required", "text", "Road section containing the stop."),
        "relative_position": PropertyRule("relative_position", "required", "number in [0, 1]", "Position along the section."),
        "absolute_position": PropertyRule("absolute_position", "required", "array of two finite numbers", "Absolute stop coordinates."),
    },
    "ZONE": {
        "id": PropertyRule("id", "required", "text", "Zone identifier."),
        "sections": PropertyRule("sections", "recognized_optional", "array of section IDs", "Sections assigned to the zone."),
        "contour": PropertyRule("contour", "recognized_optional", "geometry/list", "Contour used to construct a zone."),
    },
    "LAYER": {
        "ID": PropertyRule("ID", "required", "text", "Layer identifier."),
        "TYPE": PropertyRule("TYPE", "required", "resolvable Python class name", "MnMS layer class."),
        "VEH_TYPE": PropertyRule("VEH_TYPE", "required", "resolvable Python class name", "Vehicle class."),
        "DEFAULT_SPEED": PropertyRule("DEFAULT_SPEED", "required", "positive number", "Default layer speed."),
        "SERVICES": PropertyRule("SERVICES", "required", "array of objects", "Mobility services in the layer."),
        "NODES": PropertyRule("NODES", "recognized_optional", "array of objects", "Simple-layer graph nodes."),
        "LINKS": PropertyRule("LINKS", "recognized_optional", "array of objects", "Simple-layer graph links."),
        "MAP_ROADDB": PropertyRule("MAP_ROADDB", "recognized_optional", "object", "Maps layer nodes and links to road objects."),
        "LINES": PropertyRule("LINES", "recognized_optional", "array of objects", "Public-transport lines."),
    },
    "LINE": {
        "ID": PropertyRule("ID", "required", "text", "Transit-line identifier."),
        "STOPS": PropertyRule("STOPS", "required", "array of stop IDs", "Ordered stops."),
        "SECTIONS": PropertyRule("SECTIONS", "required", "array of arrays of section IDs", "Road sections between stops."),
        "TIMETABLE": PropertyRule("TIMETABLE", "required", "array of HH:MM:SS times", "Vehicle departure times."),
        "BIDIRECTIONAL": PropertyRule("BIDIRECTIONAL", "required", "boolean", "Whether backward links are built."),
    },
    "TRANSIT_LINK": {
        "ID": PropertyRule("ID", "required", "text", "Transit-link identifier."),
        "UPSTREAM": PropertyRule("UPSTREAM", "required", "text", "Upstream graph node."),
        "DOWNSTREAM": PropertyRule("DOWNSTREAM", "required", "text", "Downstream graph node."),
        "LENGTH": PropertyRule("LENGTH", "required", "finite non-negative number", "Transit-link length."),
        "COSTS": PropertyRule("COSTS", "required", "object", "Mobility-service costs."),
    },
}

ODLAYER_PROPERTY_RULES: dict[str, PropertyRule] = {
    "ORIGINS": PropertyRule("ORIGINS", "required", "object of identifier to [x, y]", "Origin identifiers mapped to finite coordinates."),
    "DESTINATIONS": PropertyRule("DESTINATIONS", "required", "object of identifier to [x, y]", "Destination identifiers mapped to finite coordinates."),
}


def classify_demand_columns(header: list[str]) -> dict[str, Any]:
    """Classify a CSV header without renaming or modifying it."""
    classifications: dict[str, dict[str, str]] = {}
    for name in header:
        rule = DEMAND_COLUMNS.get(name)
        if rule is None:
            classifications[name] = {
                "category": "unknown",
                "expected_type": "unknown",
                "description": "Unknown property; MnMS does not define a standard interpretation.",
            }
        else:
            classifications[name] = {
                "category": rule.kind,
                "expected_type": rule.expected_type,
                "description": rule.description,
            }
    return {
        "required": [name for name in header if classifications[name]["category"] == "required"],
        "recognized_optional": [name for name in header if classifications[name]["category"] == "recognized_optional"],
        "deprecated": [name for name in header if classifications[name]["category"] == "deprecated"],
        "unknown": [name for name in header if classifications[name]["category"] == "unknown"],
        "classifications": classifications,
    }


def classify_json_properties(
    properties: dict[str, Any],
    category: str,
) -> dict[str, list[str]]:
    """Classify known and unknown properties in one JSON object."""
    rules = NETWORK_PROPERTY_RULES.get(category, {})
    required = [name for name, rule in rules.items() if rule.kind == "required" and name not in properties]
    recognized = [name for name in properties if name in rules]
    unknown = [name for name in properties if name not in rules]
    return {
        "required": required,
        "recognized": recognized,
        "unknown": unknown,
    }

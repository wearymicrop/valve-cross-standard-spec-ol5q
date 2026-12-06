"""Flange and nominal diameter canonical equivalence map with Tarjan cycle detection."""

from .contracts import AliasEdge, CanonResolution, CycleDiagnostic
from .service import FlangeCanonService

__all__ = [
    "AliasEdge",
    "CanonResolution",
    "CycleDiagnostic",
    "FlangeCanonService",
]

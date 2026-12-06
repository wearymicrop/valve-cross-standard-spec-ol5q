"""Dictionary edition gate with optimistic locking, cycle check, and window validation."""

from .contracts import EditionPromotionReceipt, EditionTransitionRequest
from .service import DictEditionGateService

__all__ = [
    "DictEditionGateService",
    "EditionPromotionReceipt",
    "EditionTransitionRequest",
]

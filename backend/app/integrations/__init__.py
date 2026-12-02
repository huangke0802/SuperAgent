"""Company-wide integration configuration (System Settings → 连接配置)."""

from .definitions import DEFINITIONS, DEFINITIONS_BY_KEY
from .service import IntegrationService

__all__ = ["DEFINITIONS", "DEFINITIONS_BY_KEY", "IntegrationService"]

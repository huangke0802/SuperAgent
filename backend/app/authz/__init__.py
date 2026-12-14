"""Central authorization primitives shared by collaboration APIs."""

from .guard import (
    Decision,
    Principal,
    ResourceRef,
    authorize,
    principal_from_auth_data,
    resource_roles,
)

__all__ = [
    "Decision",
    "Principal",
    "ResourceRef",
    "authorize",
    "principal_from_auth_data",
    "resource_roles",
]

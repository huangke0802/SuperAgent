from __future__ import annotations


class RuntimeError(Exception):
    """Base class for runtime failures with a stable error category."""

    category = "runtime_error"

    def __init__(self, message: str, *, category: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if category is not None:
            self.category = category


class RuntimeValidationError(RuntimeError):
    category = "invalid_request"


class ConfigInvalid(RuntimeError):
    category = "invalid_config"


class PluginUnavailable(RuntimeError):
    category = "plugin_unavailable"


class CapabilityUnsupported(RuntimeError):
    category = "capability_unsupported"


class LaunchSpecInvalid(RuntimeError):
    category = "invalid_launch_spec"


class ProtocolFailure(RuntimeError):
    category = "protocol_error"


class CleanupUnconfirmed(RuntimeError):
    category = "cleanup_unconfirmed"

    def __init__(self, message: str, *, resource_id: str | None = None) -> None:
        super().__init__(message)
        self.resource_id = resource_id


class RunNotFound(RuntimeError):
    category = "run_not_found"


class ConsumerConflict(RuntimeError):
    category = "consumer_exists"

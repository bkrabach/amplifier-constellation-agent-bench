"""Target instance drivers and registry."""
from __future__ import annotations

from .amplifier_agent import AmplifierAgentDriver
from .base import (
    ProvisionContext,
    ProvisionedTarget,
    TargetDriver,
    get_driver,
    list_drivers,
    register_driver,
)
from .code_agent import CodeAgentDriver
from .fixture import ScriptedFixtureDriver
from .native import NativeRuntimeDriver

register_driver(ScriptedFixtureDriver())
register_driver(CodeAgentDriver())
register_driver(NativeRuntimeDriver())
register_driver(AmplifierAgentDriver())

__all__ = [
    "AmplifierAgentDriver",
    "CodeAgentDriver",
    "NativeRuntimeDriver",
    "ProvisionContext",
    "ProvisionedTarget",
    "ScriptedFixtureDriver",
    "TargetDriver",
    "get_driver",
    "list_drivers",
    "register_driver",
]

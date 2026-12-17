"""Research-first extensible harness layers built on mini-swe-agent protocols."""

from minisweagent.harness.builtin_tools import register_builtin_tools
from minisweagent.harness.core import HarnessAgent, HarnessAgentConfig
from minisweagent.harness.extensions import (
    HARNESS_API_VERSION,
    ExtensionAPI,
    ExtensionDiagnostic,
    ExtensionManifest,
    ExtensionRuntime,
    Permission,
    PermissionDeniedError,
)
from minisweagent.harness.hooks import HookBus, HookContext, HookType, ToolDecision
from minisweagent.harness.models import HarnessModel, HarnessModelConfig, ModelCapabilities
from minisweagent.harness.skills import ActivatedSkill, Skill, SkillDiagnostic, SkillManager, SkillMetadata
from minisweagent.harness.tools import ToolExecutor, ToolPermission, ToolRegistry, ToolSpec, tool
from minisweagent.harness.types import (
    CancelledExecution,
    CancelToken,
    ExecutionPhase,
    ResourceLimits,
    RunMetrics,
    TokenUsage,
)

__all__ = [
    "ActivatedSkill",
    "CancelToken",
    "CancelledExecution",
    "ExecutionPhase",
    "ExtensionAPI",
    "ExtensionDiagnostic",
    "ExtensionManifest",
    "ExtensionRuntime",
    "HARNESS_API_VERSION",
    "HarnessAgent",
    "HarnessAgentConfig",
    "HarnessModel",
    "HarnessModelConfig",
    "HookBus",
    "HookContext",
    "HookType",
    "ModelCapabilities",
    "Permission",
    "PermissionDeniedError",
    "ResourceLimits",
    "RunMetrics",
    "Skill",
    "SkillDiagnostic",
    "SkillManager",
    "SkillMetadata",
    "TokenUsage",
    "ToolDecision",
    "ToolExecutor",
    "ToolPermission",
    "ToolRegistry",
    "ToolSpec",
    "register_builtin_tools",
    "tool",
]

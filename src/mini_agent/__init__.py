"""Top-level Python SDK package for the Research-First Extensible Agent Harness."""

import os
import sys
from pathlib import Path

if Path(sys.argv[0]).name.startswith("mini-agent") or any(
    flag in sys.argv for flag in ("--json", "--json-stream", "--headless")
):
    os.environ.setdefault("MSWEA_SILENT_STARTUP", "1")
    os.environ.setdefault("MSWEA_CONFIGURED", "true")

from minisweagent import __version__
from minisweagent.harness.backends import (
    BackendSecurityConfig,
    CIRunnerBackend,
    DockerBackend,
    KubernetesBackend,
    ModalBackend,
    NetworkPolicy,
    SandboxedLocalBackend,
    get_backend,
)
from minisweagent.harness.context import (
    ContextBudgeter,
    ContextCompressor,
    ContextPipeline,
    RepoContextProvider,
    SkillCatalogProvider,
)
from minisweagent.harness.core import HarnessAgent, HarnessAgentConfig
from minisweagent.harness.extensions import (
    HARNESS_API_VERSION,
    ExtensionAPI,
    ExtensionManifest,
    ExtensionRuntime,
    Permission,
    PermissionDeniedError,
)
from minisweagent.harness.hooks import HookBus, HookContext, HookType, ToolDecision
from minisweagent.harness.mcp import MCPClient, MCPManager, MCPServerConfig, create_mcp_extension
from minisweagent.harness.models import HarnessModel, HarnessModelConfig, ModelCapabilities
from minisweagent.harness.profiles import BUILTIN_PROFILES, ProfileConfig, ProfileName, get_profile
from minisweagent.harness.research import (
    AblationReport,
    AblationRunner,
    AblationVariant,
    BenchmarkTask,
    LocalVerificationSuite,
    TrajectoryIntegrityScanner,
    VerificationOutcome,
)
from minisweagent.harness.sdk import HarnessSession, create_session, run_task
from minisweagent.harness.security import ProjectTrustManager, SecretRedactor, TrustDecision
from minisweagent.harness.sessions import SessionManager
from minisweagent.harness.skills import SkillManager
from minisweagent.harness.tools import ToolExecutor, ToolPermission, ToolRegistry, ToolSpec, tool
from minisweagent.harness.types import CancelToken, ExecutionPhase, ResourceLimits, RunMetrics, TokenUsage

__all__ = [
    "BUILTIN_PROFILES",
    "AblationReport",
    "AblationRunner",
    "AblationVariant",
    "BackendSecurityConfig",
    "BenchmarkTask",
    "CIRunnerBackend",
    "CancelToken",
    "ContextBudgeter",
    "ContextCompressor",
    "ContextPipeline",
    "DockerBackend",
    "ExecutionPhase",
    "ExtensionAPI",
    "ExtensionManifest",
    "ExtensionRuntime",
    "HARNESS_API_VERSION",
    "HarnessAgent",
    "HarnessAgentConfig",
    "HarnessModel",
    "HarnessModelConfig",
    "HarnessSession",
    "HookBus",
    "HookContext",
    "HookType",
    "KubernetesBackend",
    "LocalVerificationSuite",
    "MCPClient",
    "MCPManager",
    "MCPServerConfig",
    "ModalBackend",
    "ModelCapabilities",
    "NetworkPolicy",
    "Permission",
    "PermissionDeniedError",
    "ProfileConfig",
    "ProfileName",
    "ProjectTrustManager",
    "RepoContextProvider",
    "ResourceLimits",
    "RunMetrics",
    "SandboxedLocalBackend",
    "SecretRedactor",
    "SessionManager",
    "SkillCatalogProvider",
    "SkillManager",
    "TokenUsage",
    "ToolDecision",
    "ToolExecutor",
    "ToolPermission",
    "ToolRegistry",
    "ToolSpec",
    "TrajectoryIntegrityScanner",
    "TrustDecision",
    "VerificationOutcome",
    "__version__",
    "create_mcp_extension",
    "create_session",
    "get_backend",
    "get_profile",
    "run_task",
    "tool",
]

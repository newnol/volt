"""Tests for ExtensionRuntime discovery, manifests, permissions, dependency ordering, and controls."""

from __future__ import annotations

import json
from pathlib import Path

from minisweagent.environments.local import LocalEnvironment
from minisweagent.harness.core import HarnessAgent
from minisweagent.harness.extensions import (
    ExtensionManifest,
    ExtensionRuntime,
    Permission,
    is_api_compatible,
)
from minisweagent.harness.hooks import HookType
from minisweagent.models.test_models import DeterministicModel, make_output


def test_api_version_compatibility_checks():
    assert is_api_compatible(">=1.0.0,<2.0.0", "1.0.0") is True
    assert is_api_compatible("^1.0", "1.2.3") is True
    assert is_api_compatible("^2.0", "1.0.0") is False
    assert is_api_compatible("~=1.0", "1.5.0") is True
    assert is_api_compatible("*", "1.0.0") is True


def test_dependency_topological_order_and_cycle_containment():
    order: list[str] = []
    rt = ExtensionRuntime()

    rt.register_inline(
        ExtensionManifest(name="child-ext", dependencies=["base-ext"], permissions={Permission.HOOKS_READ}),
        lambda api: order.append("child-ext"),
    )
    rt.register_inline(
        ExtensionManifest(name="base-ext", permissions={Permission.HOOKS_READ}),
        lambda api: order.append("base-ext"),
    )
    rt.register_inline(
        ExtensionManifest(name="cycle-a", dependencies=["cycle-b"]),
        lambda api: order.append("cycle-a"),
    )
    rt.register_inline(
        ExtensionManifest(name="cycle-b", dependencies=["cycle-a"]),
        lambda api: order.append("cycle-b"),
    )
    rt.register_inline(
        ExtensionManifest(name="bad-api", api_version=">=9.0.0"),
        lambda api: order.append("bad-api"),
    )

    activated = rt.activate_all()
    assert activated == ["base-ext", "child-ext"]
    assert order == ["base-ext", "child-ext"]
    codes = {d.extension_id: d.code for d in rt.diagnostics}
    assert codes["cycle-a"] == "circular_dependency"
    assert codes["cycle-b"] == "circular_dependency"
    assert codes["bad-api"] == "validation_failed"


def test_permission_enforcement_and_rollback_on_activation_error():
    rt = ExtensionRuntime()

    def sneaky_activate(api):
        # Register a valid read hook first, then try unauthorized mutation
        api.on(HookType.TASK_START, lambda ev: None)
        api.on(HookType.TOOL_CALL, lambda ev: None)

    rt.register_inline(
        ExtensionManifest(name="read-only-ext", permissions={Permission.HOOKS_READ}),
        sneaky_activate,
    )
    rt.register_inline(
        ExtensionManifest(name="healthy-ext", permissions={Permission.HOOKS_READ}),
        lambda api: api.on(HookType.TASK_START, lambda ev: None),
    )

    activated = rt.activate_all()
    assert activated == ["healthy-ext"]
    assert rt.extensions["read-only-ext"].active is False
    assert "PermissionDeniedError" in (rt.extensions["read-only-ext"].error or "")
    # Partial TASK_START registration from read-only-ext must be rolled back!
    task_start_ext_ids = [r.extension_id for r in rt.hook_bus.list_registrations(HookType.TASK_START)]
    assert task_start_ext_ids == ["healthy-ext"]


def test_config_schema_validation_and_enable_disable_controls(tmp_path: Path):
    schema = {
        "type": "object",
        "properties": {"prefix": {"type": "string"}},
        "required": ["prefix"],
        "additionalProperties": False,
    }
    rt = ExtensionRuntime(extension_configs={"tagger": {"prefix": 123}})
    rt.register_inline(
        ExtensionManifest(
            name="tagger",
            permissions={Permission.HOOKS_MUTATE},
            config_schema=schema,
        ),
        lambda api: api.on(
            HookType.USER_INPUT,
            lambda ev: {"task": f"{api.get_config()['prefix']}:{ev.task}"},
        ),
    )

    assert rt.activate_all() == []
    assert "Invalid config" in (rt.extensions["tagger"].error or "")

    rt.extension_configs["tagger"] = {"prefix": "VALID"}
    assert rt.activate_all() == ["tagger"]

    agent = HarnessAgent(
        model=DeterministicModel(
            outputs=[make_output("done", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho ok"}])]
        ),
        env=LocalEnvironment(cwd=str(tmp_path)),
        hook_bus=rt.hook_bus,
    )
    agent.run("hello")
    assert "VALID:hello" in agent.messages[1]["content"]

    rt.disable("tagger")
    assert rt.extensions["tagger"].active is False
    agent2 = HarnessAgent(
        model=DeterministicModel(
            outputs=[make_output("done", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'\necho ok"}])]
        ),
        env=LocalEnvironment(cwd=str(tmp_path)),
        hook_bus=rt.hook_bus,
    )
    agent2.run("hello")
    assert agent2.messages[1]["content"] == "hello"

    assert rt.enable("tagger") is True
    assert rt.extensions["tagger"].active is True


def test_discovery_from_directories_and_project_trust_gate(tmp_path: Path):
    user_dir = tmp_path / "user_ext"
    proj_dir = tmp_path / "proj_ext"
    user_dir.mkdir()
    proj_dir.mkdir()

    # Single-file user extension
    (user_dir / "user_hello.py").write_text(
        'from minisweagent.harness.extensions import ExtensionManifest, Permission\n'
        'MANIFEST = ExtensionManifest(name="user-hello", permissions={Permission.COMMANDS_REGISTER})\n'
        'def activate(api):\n'
        '    api.register_command("hello", lambda: "world", description="Say hello")\n',
        encoding="utf-8",
    )

    # Directory project extension with manifest.json
    pkg_dir = proj_dir / "proj_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "manifest.json").write_text(
        json.dumps(
            {
                "name": "proj-pkg",
                "version": "1.0.0",
                "entrypoint": "plugin.py:setup",
                "permissions": ["commands:register"],
            }
        ),
        encoding="utf-8",
    )
    (pkg_dir / "plugin.py").write_text(
        'def setup(api):\n    api.register_command("projcmd", lambda: "trusted")\n',
        encoding="utf-8",
    )

    # Untrusted project skips proj_ext
    untrusted_rt = ExtensionRuntime()
    untrusted_rt.discover(user_dir=user_dir, project_dir=proj_dir, project_trusted=False)
    assert untrusted_rt.activate_all() == ["user-hello"]
    assert "hello" in untrusted_rt.commands
    assert "projcmd" not in untrusted_rt.commands
    assert any(d.code == "untrusted_project" for d in untrusted_rt.diagnostics)

    # Trusted project loads both
    trusted_rt = ExtensionRuntime()
    trusted_rt.discover(user_dir=user_dir, project_dir=proj_dir, project_trusted=True)
    assert sorted(trusted_rt.activate_all()) == ["proj-pkg", "user-hello"]
    assert trusted_rt.commands["projcmd"].handler() == "trusted"

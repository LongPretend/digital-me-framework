#!/usr/bin/env python3

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("activate-digital-me-project.py")


class ActivateDigitalMeProjectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="runtime-fixture-")
        cls.addClassCleanup(temporary.cleanup)
        cls.runtime_root = Path(temporary.name)
        required = (
            "AGENTS.md",
            "context/distilled/runtime-brief.md",
            "context/distilled/bootstrap-context.md",
            "context/distilled/communication-brief.md",
            "context/index.md",
            "skills/index.md",
            "private/persona/runtime-core.md",
            "scripts/digital-me-context-pack.sh",
            "scripts/digital-me-recall-hook.py",
            "scripts/digital-me-session-distill.py",
            "scripts/digital-me-session-memory.py",
            "scripts/configure-openviking-session-memory.py",
            "scripts/resolve-codex-luna-model.py",
        )
        for relative in required:
            destination = cls.runtime_root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if relative.startswith("scripts/"):
                shutil.copyfile(SCRIPT.parent / Path(relative).name, destination)
            elif relative == "context/distilled/runtime-brief.md":
                destination.write_text("版本：v1.2\n", encoding="utf-8")
            else:
                destination.write_text("Synthetic runtime fixture.\n", encoding="utf-8")

    def run_script(self, project: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(project), "--root", str(self.runtime_root), *args],
            text=True,
            capture_output=True,
            check=False,
        )

    def seed_unmanaged(self, project: Path) -> dict[Path, str]:
        files = {
            project / "AGENTS.md": "# User AGENTS\n\nKeep this rule.\n",
            project / "CLAUDE.md": "# User CLAUDE\n\nKeep Claude content.\n",
            project / ".workbuddy/digital-me.md": "# User WorkBuddy\n\nKeep marker notes.\n",
        }
        for path, content in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        return files

    def test_dry_run_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            files = self.seed_unmanaged(project)
            result = self.run_script(project, "--dry-run")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertIn("DRY_RUN", result.stdout)
            for path, content in files.items():
                self.assertEqual(path.read_text(encoding="utf-8"), content)
            self.assertFalse((project / ".digital-me").exists())
            self.assertFalse((project / ".codex").exists())

    def test_install_check_and_reinstall_are_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            files = self.seed_unmanaged(project)
            result = self.run_script(project)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            for path, content in files.items():
                self.assertIn(content.rstrip(), path.read_text(encoding="utf-8"))
            manifest = project / ".digital-me/runtime-manifest.md"
            state_path = project / ".digital-me/activation-state.json"
            execution_agent = project / ".codex/agents/execution-agent.toml"
            self.assertTrue(manifest.is_file())
            manifest_text = manifest.read_text(encoding="utf-8")
            self.assertIn("简单问题直接回答，复杂内容才按实际需要分层", manifest_text)
            self.assertIn("不固定使用三段式、三点式或咨询报告式标题", manifest_text)
            self.assertIn("避免“不是 A，而是 B”", manifest_text)
            self.assertIn("输出范围跟随用户当前问题", manifest_text)
            self.assertIn("方案必须反映真实约束", manifest_text)
            self.assertIn("自动、幂等地写入", manifest_text)
            self.assertIn("missed_distillation", manifest_text)
            self.assertIn("不阻塞任务", manifest_text)
            self.assertIn("不输出补录命令或伪造 receipt", manifest_text)
            self.assertNotIn("缺失 receipt 时阻止一次", manifest_text)
            self.assertNotIn("第二次 Stop", manifest_text)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["runtime_version"], "10.7")
            self.assertTrue(
                json.loads(
                    (project / ".digital-me/session-memory.json").read_text(encoding="utf-8")
                )["enabled"]
            )
            self.assertEqual(state["target_agents"], ["codex", "claude", "workbuddy"])
            agent_text = execution_agent.read_text(encoding="utf-8")
            self.assertIn("OPTIONAL BOUNDED WORKER v10.7", agent_text)
            self.assertNotRegex(agent_text, r"(?m)^(model|model_reasoning_effort)\s*=")
            self.assertIn("deterministic subagent gate", agent_text)
            self.assertIn("resolve-codex-luna-model.py", agent_text)
            self.assertIn("gpt-6-luna", agent_text)
            self.assertIn("gpt-5.6-luna", agent_text)
            self.assertIn("仅同一命名空间的该 entry 缺失时回退", agent_text)
            self.assertIn('reasoning_effort = "max"', agent_text)
            self.assertNotIn('reasoning_effort = "medium"', agent_text)
            self.assertNotIn("profile@example.test--gpt-6-luna", agent_text)
            for path in files:
                adapter = path.read_text(encoding="utf-8")
                self.assertEqual(adapter.count("BEGIN DIGITAL ME ACTIVATION"), 1)
                self.assertEqual(adapter.count("END DIGITAL ME ACTIVATION"), 1)
                self.assertIn("DIGITAL ME ACTIVATION VERSION: 10.7", adapter)
                self.assertIn("scope 清晰", adapter)
                self.assertIn("可独立验收", adapter)
                if path in {project / "AGENTS.md", project / "CLAUDE.md"}:
                    self.assertIn("自动、幂等地写入", adapter)
                    self.assertIn("missed_distillation", adapter)
                    self.assertIn("不阻塞任务", adapter)
                    self.assertIn("不输出补录命令或伪造 receipt", adapter)
                    self.assertNotIn("缺失 receipt 时阻止一次", adapter)
                    self.assertNotIn("第二次 Stop", adapter)
                else:
                    self.assertIn("不宣称有等同的 Stop hook fallback", adapter)
                if path == project / "AGENTS.md":
                    self.assertIn("bounded execution gate", adapter)
                    self.assertIn("GPT-6 Sol", adapter)
                    self.assertIn("GPT-6 Astra", adapter)
                    self.assertIn("必须自动委派", adapter)
                    self.assertIn("Routing receipt", adapter)
                    self.assertIn("每个 turn 最多创建一个", adapter)
                    self.assertNotIn("短任务", adapter)
                    self.assertIn("resolve-codex-luna-model.py", adapter)
                    self.assertIn('reasoning_effort = "max"', adapter)
                    self.assertNotIn('reasoning_effort = "medium"', adapter)
                    self.assertNotIn("profile@example.test--gpt-6-luna", adapter)
            check = self.run_script(project, "--check")
            self.assertEqual(check.returncode, 0, check.stderr + check.stdout)
            managed = [manifest, state_path, execution_agent, *files]
            before = {path: path.read_bytes() for path in managed}
            reinstall = self.run_script(project)
            self.assertEqual(reinstall.returncode, 0, reinstall.stderr + reinstall.stdout)
            self.assertEqual(before, {path: path.read_bytes() for path in managed})

    def test_tamper_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.seed_unmanaged(project)
            self.assertEqual(self.run_script(project).returncode, 0)
            agents = project / "AGENTS.md"
            agents.write_text(
                agents.read_text(encoding="utf-8").replace(
                    "DIGITAL ME ACTIVATION VERSION: 10.7",
                    "DIGITAL ME ACTIVATION VERSION: tampered",
                ),
                encoding="utf-8",
            )
            check = self.run_script(project, "--check")
            self.assertNotEqual(check.returncode, 0)
            self.assertIn("managed_block_drift", check.stdout)

    def test_managed_optional_worker_can_be_upgraded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.seed_unmanaged(project)
            self.assertEqual(self.run_script(project).returncode, 0)
            worker = project / ".codex/agents/execution-agent.toml"
            worker.write_text(
                worker.read_text(encoding="utf-8").replace(
                    "Digital Me optional bounded worker",
                    "Digital Me stale optional bounded worker",
                ),
                encoding="utf-8",
            )
            upgraded = self.run_script(project)
            self.assertEqual(upgraded.returncode, 0, upgraded.stderr + upgraded.stdout)
            self.assertNotIn("stale optional", worker.read_text(encoding="utf-8"))
            self.assertEqual(self.run_script(project, "--check").returncode, 0)

    def test_luna_spawn_contract_requires_explicit_max_without_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.assertEqual(self.run_script(project).returncode, 0)
            adapter = (project / "AGENTS.md").read_text(encoding="utf-8")
            worker = (project / ".codex/agents/execution-agent.toml").read_text(
                encoding="utf-8"
            )
            for content in (adapter, worker):
                self.assertIn("stdout", content)
                self.assertRegex(content, r"完整(?: resolved model)? ID")
                self.assertIn('reasoning_effort = "max"', content)
                self.assertIn("使用默认 effort", content)
                self.assertIn("降级 effort", content)
                self.assertNotIn('reasoning_effort = "medium"', content)

    def test_generated_routing_policy_accepts_exact_native_slugs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.assertEqual(self.run_script(project).returncode, 0)
            contents = (
                (project / ".digital-me/runtime-manifest.md").read_text(
                    encoding="utf-8"
                ),
                (project / "AGENTS.md").read_text(encoding="utf-8"),
                (project / ".codex/agents/execution-agent.toml").read_text(
                    encoding="utf-8"
                ),
            )
            for content in contents:
                with self.subTest(content=content[:40]):
                    self.assertIn(
                        "无 `--` 的 native slug 仅在与 live registry slug 完全相同时可用",
                        content,
                    )
                    self.assertIn(
                        "带 `--` 的 qualified ID 保留完整 profile，并只解析同 profile 的 Luna",
                        content,
                    )
                    self.assertIn("两种 namespace 不得交叉 fallback", content)
                    self.assertIn(
                        "不得根据 family 名猜测 registry 未列出的 model ID", content
                    )
                    self.assertNotIn("native tool 没有 family-only override", content)
                    self.assertNotIn("裸模型", content)

    def test_sol_and_astra_bounded_execution_is_mandatory_and_observable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.assertEqual(self.run_script(project).returncode, 0)
            manifest = (project / ".digital-me/runtime-manifest.md").read_text(
                encoding="utf-8"
            )
            adapter = (project / "AGENTS.md").read_text(encoding="utf-8")
            worker = (project / ".codex/agents/execution-agent.toml").read_text(
                encoding="utf-8"
            )
            for content in (manifest, adapter):
                self.assertIn("bounded execution gate", content)
                self.assertIn("GPT-6 Sol", content)
                self.assertIn("GPT-6 Astra", content)
                self.assertIn("必须自动委派", content)
                self.assertIn("Routing receipt", content)
                self.assertIn("每个 turn 最多创建一个", content)
                self.assertIn("GPT-5.6 Luna 或 GPT-6 Luna", content)
                self.assertIn("DIRECT_EXECUTION", content)
                self.assertIn("缺失时", content)
                self.assertIn("GPT-5.6 Luna", content)
            self.assertIn("支持的非 Luna 主模型 bounded execution gate 本身即满足", worker)
            self.assertIn("关键判断和方案选择已经由主 Agent 完成", worker)
            self.assertIn("material architecture", worker)
            self.assertIn("reasoning_effort = \"max\"", worker)
            self.assertIn("纯问答", worker)
            self.assertNotIn("短任务", worker)

    def test_workbuddy_only_does_not_install_other_adapters(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            result = self.run_script(project, "--agents", "workbuddy")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertTrue((project / ".workbuddy/digital-me.md").is_file())
            self.assertFalse((project / "AGENTS.md").exists())
            self.assertFalse((project / "CLAUDE.md").exists())
            self.assertFalse((project / ".codex").exists())
            state = json.loads(
                (project / ".digital-me/activation-state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["target_agents"], ["workbuddy"])

    def test_agent_scope_check_accepts_subset_of_all_installation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.assertEqual(self.run_script(project).returncode, 0)
            for agent in ("codex", "claude", "workbuddy"):
                check = self.run_script(project, "--agents", agent, "--check")
                self.assertEqual(check.returncode, 0, check.stderr + check.stdout)

    def test_legacy_workbuddy_adapter_is_migrated_without_duplicate_rules(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            legacy = project / ".workbuddy/digital-me.md"
            legacy.parent.mkdir(parents=True)
            legacy.write_text(
                "---\ndigital_me: enabled\n---\n\n# Digital Me Project Activation\n\n"
                "This WorkBuddy project uses a configured local Digital Me workspace.\n",
                encoding="utf-8",
            )
            result = self.run_script(project, "--agents", "workbuddy")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            content = legacy.read_text(encoding="utf-8")
            self.assertNotIn("This WorkBuddy project uses", content)
            self.assertEqual(content.count("BEGIN DIGITAL ME ACTIVATION"), 1)

    def test_legacy_execution_agent_is_migrated_to_optional_worker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            execution_agent = project / ".codex/agents/execution-agent.toml"
            execution_agent.parent.mkdir(parents=True)
            execution_agent.write_text(
                '# DIGITAL ME MANAGED EXECUTION AGENT v9\n'
                'name = "execution_agent"\n'
                'model_reasoning_effort = "high"\n',
                encoding="utf-8",
            )
            result = self.run_script(project, "--agents", "codex")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            content = execution_agent.read_text(encoding="utf-8")
            self.assertIn("OPTIONAL BOUNDED WORKER v10.7", content)
            self.assertNotRegex(content, r"(?m)^(model|model_reasoning_effort)\s*=")
            self.assertNotIn("唯一", content)
            self.assertNotIn("mandatory", content.lower())

    def test_unmanaged_execution_agent_conflict_is_preserved_and_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            execution_agent = project / ".codex/agents/execution-agent.toml"
            execution_agent.parent.mkdir(parents=True)
            original = 'name = "user_owned_agent"\n'
            execution_agent.write_text(original, encoding="utf-8")
            result = self.run_script(project, "--agents", "codex")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unmanaged_execution_agent_conflict", result.stdout)
            self.assertEqual(execution_agent.read_text(encoding="utf-8"), original)

    def test_session_memory_off_is_persistent_and_checked(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            result = self.run_script(project, "--session-memory", "off")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            config = project / ".digital-me/session-memory.json"
            self.assertFalse(json.loads(config.read_text(encoding="utf-8"))["enabled"])
            reinstall = self.run_script(project)
            self.assertEqual(reinstall.returncode, 0, reinstall.stderr + reinstall.stdout)
            self.assertFalse(json.loads(config.read_text(encoding="utf-8"))["enabled"])
            self.assertEqual(self.run_script(project, "--check").returncode, 0)

    def test_hook_merge_preserves_existing_entries(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            codex_hooks = project / ".codex/hooks.json"
            claude_settings = project / ".claude/settings.json"
            codex_hooks.parent.mkdir(parents=True)
            claude_settings.parent.mkdir(parents=True)
            codex_hooks.write_text(
                json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "user-stop"}]}]}}),
                encoding="utf-8",
            )
            claude_settings.write_text(
                json.dumps({"permissions": {"allow": ["Read"]}}),
                encoding="utf-8",
            )
            result = self.run_script(project)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            codex = json.loads(codex_hooks.read_text(encoding="utf-8"))
            commands = [
                hook["command"]
                for entry in codex["hooks"]["Stop"]
                for hook in entry["hooks"]
            ]
            self.assertIn("user-stop", commands)
            self.assertTrue(any("digital-me-session-memory.py" in command for command in commands))
            self.assertTrue(any("digital-me-recall-hook.py" in command for command in commands))
            claude = json.loads(claude_settings.read_text(encoding="utf-8"))
            self.assertEqual(claude["permissions"], {"allow": ["Read"]})

    def test_check_fails_when_receipt_hook_is_removed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.assertEqual(self.run_script(project).returncode, 0)
            hooks_path = project / ".codex/hooks.json"
            payload = json.loads(hooks_path.read_text(encoding="utf-8"))
            for event, entries in list(payload["hooks"].items()):
                payload["hooks"][event] = [
                    entry
                    for entry in entries
                    if not any(
                        "digital-me-recall-hook.py" in hook.get("command", "")
                        for hook in entry.get("hooks", [])
                    )
                ]
            hooks_path.write_text(json.dumps(payload), encoding="utf-8")
            check = self.run_script(project, "--agents", "codex", "--check")
            self.assertNotEqual(check.returncode, 0)
            self.assertIn("lifecycle_hook_drift agent=codex", check.stdout)


if __name__ == "__main__":
    unittest.main()

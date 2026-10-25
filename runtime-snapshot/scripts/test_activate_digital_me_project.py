#!/usr/bin/env python3

from __future__ import annotations

import json
import shutil
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("activate-digital-me-project.py")


class ActivateDigitalMeProjectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="de-", dir="/private/tmp")
        cls.addClassCleanup(temporary.cleanup)
        cls.runtime_root = Path(temporary.name)
        spec = importlib.util.spec_from_file_location("activation_fixture", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for missing in module.validate_runtime_root(cls.runtime_root):
            missing.parent.mkdir(parents=True, exist_ok=True)
            if missing.parts[-2] == "scripts":
                shutil.copyfile(SCRIPT.parent / missing.name, missing)
            else:
                missing.write_text("版本：v1.3\nSynthetic fixture.\n")

    def run_script(
        self, project: Path, *args: str, root: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(SCRIPT), str(project)]
        command.extend(["--root", str(root if root is not None else self.runtime_root)])
        command.extend(args)
        return subprocess.run(
            command,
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
            self.assertIn(str(project / "PITFALLS.md"), result.stdout)
            for path, content in files.items():
                self.assertEqual(path.read_text(encoding="utf-8"), content)
            self.assertFalse((project / ".digital-me").exists())
            self.assertFalse((project / ".codex").exists())
            self.assertFalse((project / "PITFALLS.md").exists())

    def test_execution_principles_and_missing_pitfalls_do_not_block_activation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.seed_unmanaged(project)

            result = self.run_script(project, "--dry-run")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertFalse((project / "PITFALLS.md").exists())

            result = self.run_script(project)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertFalse((project / "PITFALLS.md").exists())
            manifest_path = project / ".digital-me/runtime-manifest.md"
            manifest_text = manifest_path.read_text(encoding="utf-8")
            principles = manifest_text.split("## 执行原则\n", 1)[1].split(
                "\n## 数据、隐私与 OpenViking", 1
            )[0]
            principle_lines = [
                line for line in principles.splitlines() if line.startswith("- ")
            ]
            self.assertEqual(len(principle_lines), 4)
            self.assertIn(str(project / "PITFALLS.md"), principles)
            self.assertIn("以第一性原理思考", principles)
            self.assertIn("真实目标、约束和成功标准", principles)
            self.assertIn("不直接套用惯例或模板", principles)
            self.assertIn("新实质执行任务前查相关项", principles)
            self.assertIn("已验证的问题合并写回", principles)
            self.assertIn("文件不存在时不创建空文件", principles)
            self.assertIn("performance budget / baseline", principles)
            self.assertIn("代表性负载", principles)
            self.assertIn("预算未知时标记 gap，不假装通过", principles)
            self.assertIn(
                "Avoid unnecessary secondary labels and descriptions. Let the layout do the explaining.",
                principles,
            )
            self.assertIn("保留必要的操作、错误和无障碍标签", principles)
            self.assertNotIn("private/persona", principles)
            self.assertNotIn("private 正文", principles)

            check = self.run_script(project, "--check")
            self.assertEqual(check.returncode, 0, check.stderr + check.stdout)
            before = manifest_path.read_bytes()
            reinstall = self.run_script(project)
            self.assertEqual(reinstall.returncode, 0, reinstall.stderr + reinstall.stdout)
            self.assertEqual(manifest_path.read_bytes(), before)
            self.assertFalse((project / "PITFALLS.md").exists())
            check = self.run_script(project, "--check")
            self.assertEqual(check.returncode, 0, check.stderr + check.stdout)

    def test_existing_pitfalls_content_survives_reinstall(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.seed_unmanaged(project)
            pitfalls = project / "PITFALLS.md"
            original = "# Project pitfalls\n\nExisting verified note.\n"
            pitfalls.write_text(original, encoding="utf-8")

            install = self.run_script(project)
            self.assertEqual(install.returncode, 0, install.stderr + install.stdout)
            self.assertEqual(pitfalls.read_text(encoding="utf-8"), original)
            reinstall = self.run_script(project)
            self.assertEqual(reinstall.returncode, 0, reinstall.stderr + reinstall.stdout)
            self.assertEqual(pitfalls.read_text(encoding="utf-8"), original)
            check = self.run_script(project, "--check")
            self.assertEqual(check.returncode, 0, check.stderr + check.stdout)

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
            root = Path(__file__).resolve().parents[1]
            ov_reference = (root / "context/distilled/runtime-ov-reference.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("runtime-brief.md", manifest_text)
            self.assertIn("runtime-core.md", manifest_text)
            self.assertIn("自动、幂等写", ov_reference)
            self.assertIn("missed_distillation", ov_reference)
            self.assertIn("不阻塞任务", ov_reference)
            self.assertIn("不输出补录命令", ov_reference)
            self.assertNotIn("缺失 receipt 时阻止一次", ov_reference)
            self.assertNotIn("第二次 Stop", ov_reference)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["runtime_version"], "10.9")
            self.assertTrue(
                json.loads(
                    (project / ".digital-me/session-memory.json").read_text(encoding="utf-8")
                )["enabled"]
            )
            self.assertEqual(state["target_agents"], ["codex", "claude", "workbuddy"])
            session_memory = json.loads(
                (project / ".digital-me/session-memory.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                session_memory["agents"]["opencode"],
                {
                    "capture": True,
                    "adapter": "official-plugin",
                    "memory_target": "viking://user/default/memories",
                    "events": [
                        "session-start",
                        "chat.message",
                        "session.idle",
                        "session.compacting",
                        "session.end",
                    ],
                },
            )
            self.assertEqual(session_memory["official_plugin"]["recall_peer_scope"], "all")
            self.assertEqual(session_memory["official_plugin"]["peer_source"], "none")
            self.assertTrue(session_memory["official_plugin"]["self_enabled"])
            self.assertTrue(session_memory["official_plugin"]["peer_enabled"])
            workbuddy = session_memory["agents"]["workbuddy"]
            self.assertEqual(workbuddy["adapter"], "official-ingest")
            self.assertEqual(workbuddy["memory_target"], "self+peer")
            self.assertEqual(workbuddy["recall_peer_scope"], "all")
            self.assertEqual(workbuddy["source_peer_attribution"], "preserved")
            self.assertEqual(workbuddy["recall"], "explicit-official-mcp")
            self.assertFalse(workbuddy["automatic_prompt_injection"])
            self.assertFalse(workbuddy["history_backfill"])
            self.assertIn("runtime-ov-reference.md", manifest_text)
            agent_text = execution_agent.read_text(encoding="utf-8")
            self.assertIn("OPTIONAL BOUNDED WORKER v10.8", agent_text)
            self.assertNotRegex(agent_text, r"(?m)^(model|model_reasoning_effort)\s*=")
            self.assertIn("deterministic subagent gate", agent_text)
            self.assertIn("resolve-codex-luna-model.py", agent_text)
            self.assertIn("gpt-6-luna", agent_text)
            self.assertIn("gpt-5.6-luna", agent_text)
            self.assertIn("仅同一命名空间的该 entry 缺失时回退", agent_text)
            self.assertIn('reasoning_effort = "max"', agent_text)
            self.assertNotIn('reasoning_effort = "medium"', agent_text)
            self.assertNotIn("operator@example.com--gpt-6-luna", agent_text)
            for path in files:
                adapter = path.read_text(encoding="utf-8")
                self.assertEqual(adapter.count("BEGIN DIGITAL ME ACTIVATION"), 1)
                self.assertEqual(adapter.count("END DIGITAL ME ACTIVATION"), 1)
                self.assertIn("DIGITAL ME ACTIVATION VERSION: 10.9", adapter)
                self.assertIn("Canonical contract: `.digital-me/runtime-manifest.md`", adapter)
                if path == project / "AGENTS.md":
                    self.assertNotIn("Routing receipt", adapter)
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
                    "DIGITAL ME ACTIVATION VERSION: 10.9",
                    "DIGITAL ME ACTIVATION VERSION: tampered",
                ),
                encoding="utf-8",
            )
            check = self.run_script(project, "--check")
            self.assertNotEqual(check.returncode, 0)
            self.assertIn("managed_block_drift", check.stdout)

    def test_manifest_tamper_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.assertEqual(self.run_script(project).returncode, 0)
            manifest = project / ".digital-me/runtime-manifest.md"
            manifest.write_text(
                manifest.read_text(encoding="utf-8") + "\nTampered outside contract.\n",
                encoding="utf-8",
            )
            check = self.run_script(project, "--check")
            self.assertNotEqual(check.returncode, 0)
            self.assertIn("manifest_checksum_drift", check.stdout)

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
            reference = (
                Path(__file__).resolve().parents[1]
                / "context/distilled/runtime-routing-reference.md"
            ).read_text(encoding="utf-8")
            for content in (worker, reference):
                self.assertIn("stdout", content)
                self.assertRegex(content, r"完整(?: resolved model)? ID")
                self.assertIn('reasoning_effort = "max"', content)
                self.assertIn("默认 effort", content)
                self.assertIn("降级 effort", content)
                self.assertNotIn('reasoning_effort = "medium"', content)

    def test_generated_routing_policy_accepts_exact_native_slugs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.assertEqual(self.run_script(project).returncode, 0)
            manifest = (project / ".digital-me/runtime-manifest.md").read_text(
                encoding="utf-8"
            )
            reference = (
                Path(__file__).resolve().parents[1]
                / "context/distilled/runtime-routing-reference.md"
            ).read_text(encoding="utf-8")
            self.assertIn("runtime routing reference", manifest)
            self.assertIn("[runtime routing reference](<", manifest)
            self.assertIn(
                "无 `--` 的 native slug 只接受 registry 中完全相同的 native slug",
                reference,
            )
            self.assertIn(
                "带 `--` 的 qualified ID 保留完整 profile，只解析相同 profile 的 Luna",
                reference,
            )
            self.assertIn("两种 namespace 不交叉 fallback", reference)
            self.assertIn("不按 family 名猜测未列出的 model ID", reference)
            self.assertNotIn("native tool 没有 family-only override", reference)
            self.assertNotIn("裸模型", reference)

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
            reference = (
                Path(__file__).resolve().parents[1]
                / "context/distilled/runtime-routing-reference.md"
            ).read_text(encoding="utf-8")
            self.assertIn("Agent 路由 Gate", manifest)
            self.assertIn("GPT-6 Astra", manifest)
            self.assertIn("未知或无法确认的 parent fail closed", manifest)
            self.assertIn("Canonical contract: `.digital-me/runtime-manifest.md`", adapter)
            self.assertNotIn("Routing receipt", adapter)
            for phrase in (
                "bounded execution gate",
                "GPT-6 Sol",
                "GPT-6 Astra",
                "必须交给一个 `luna_executor`",
                "Routing receipt",
                "每 turn 最多一个 `luna_executor`",
                "UI 连续操作 gate",
                "decision=retain",
                "GPT-5.6 Luna 或 GPT-6 Luna",
                "DIRECT_EXECUTION",
                "live registry",
                "material architecture",
                "ambiguity/blocker",
                "不猜测、不替 parent 选方案",
                "changed files",
                "changes made",
                "tests/command result",
                "git diff summary",
                "validation status",
                "unresolved issues",
            ):
                self.assertIn(phrase, reference)
            self.assertIn("支持的非 Luna 主模型 bounded execution gate 本身即满足", worker)
            self.assertIn("关键判断和方案选择已经由主 Agent 完成", worker)
            self.assertIn("material architecture", worker)
            self.assertIn("reasoning_effort = \"max\"", worker)
            self.assertIn("纯问答", worker)
            self.assertNotIn("短任务", worker)

    def test_runtime_manifest_and_adapters_stay_compact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            self.assertEqual(self.run_script(project).returncode, 0)
            manifest = (project / ".digital-me/runtime-manifest.md").read_text(
                encoding="utf-8"
            )
            normalized_manifest = manifest.replace(str(project), "<PROJECT>")
            self.assertLessEqual(len(normalized_manifest), 5_000)
            self.assertLessEqual(len(manifest), 5_100)
            for relative in ("AGENTS.md", "CLAUDE.md", ".workbuddy/digital-me.md"):
                content = (project / relative).read_text(encoding="utf-8")
                block = content.split("<!-- BEGIN DIGITAL ME ACTIVATION -->", 1)[1].split(
                    "<!-- END DIGITAL ME ACTIVATION -->", 1
                )[0]
                self.assertLessEqual(len(block), 700, relative)

    def test_missing_runtime_reference_fails_closed_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            project = base / "project"
            root = base / "runtime"
            project.mkdir()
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
                "context/distilled/runtime-ov-reference.md",
            )
            for relative in required:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture\n", encoding="utf-8")

            for mode in ("--dry-run", "--check"):
                result = self.run_script(project, mode, root=root)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("FAIL digital_me_runtime_incomplete", result.stdout)
                self.assertIn(
                    str(root / "context/distilled/runtime-routing-reference.md"),
                    result.stdout,
                )
            self.assertFalse((project / ".digital-me").exists())

    def test_ov_policy_only_still_checks_and_dry_runs_compact_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            installed = self.run_script(project)
            self.assertEqual(installed.returncode, 0, installed.stderr + installed.stdout)
            manifest = project / ".digital-me/runtime-manifest.md"
            state = project / ".digital-me/activation-state.json"
            before = (manifest.read_bytes(), state.read_bytes())

            dry_run = self.run_script(project, "--ov-policy-only", "--dry-run")
            self.assertEqual(dry_run.returncode, 0, dry_run.stderr + dry_run.stdout)
            self.assertIn("DRY_RUN ov_policy_only", dry_run.stdout)
            check = self.run_script(project, "--ov-policy-only", "--check")
            self.assertEqual(check.returncode, 0, check.stderr + check.stdout)
            self.assertIn("PASS ov_processing_policy_current", check.stdout)
            self.assertEqual((manifest.read_bytes(), state.read_bytes()), before)

    def test_activation_card_explains_on_demand_runtime_references(self) -> None:
        card = (
            Path(__file__).resolve().parents[1] / "DIGITAL_ME_AGENT_ACTIVATION.md"
        ).read_text(encoding="utf-8")
        self.assertIn("精简的共享契约", card)
        self.assertIn("context/distilled/runtime-routing-reference.md", card)
        self.assertIn("context/distilled/runtime-ov-reference.md", card)
        self.assertIn("停止实质执行并运行 canonical `--check`", card)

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
                "This WorkBuddy project uses Operator's local Digital Me workspace.\n",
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
            self.assertIn("OPTIONAL BOUNDED WORKER v10.8", content)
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
            self.assertFalse(any("digital-me-session-memory.py" in command for command in commands))
            self.assertTrue(any("digital-me-recall-hook.py" in command for command in commands))
            self.assertNotIn("UserPromptSubmit", codex["hooks"])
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

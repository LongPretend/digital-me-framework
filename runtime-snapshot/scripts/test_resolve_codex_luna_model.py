#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).with_name("resolve-codex-luna-model.py")
SPEC = importlib.util.spec_from_file_location("resolve_codex_luna_model", SCRIPT)
assert SPEC and SPEC.loader
RESOLVER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RESOLVER)


def model_entry(slug: str, efforts: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")) -> dict:
    return {
        "slug": slug,
        "supported_reasoning_levels": [{"effort": effort} for effort in efforts],
    }


class ResolveCodexLunaModelTest(unittest.TestCase):
    def test_session_id_is_required_without_thread_fallback(self) -> None:
        with mock.patch.dict(os.environ, {"CODEX_THREAD_ID": "old-thread"}, clear=True):
            with self.assertRaisesRegex(RESOLVER.ResolutionError, "CODEX_SESSION_ID"):
                RESOLVER.current_session_id()

    def test_latest_parent_model_tracks_sol_astra_sol_switches(self) -> None:
        profile = "alternate@example.test"
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "parent.jsonl"
            registry = {
                f"{profile}--gpt-6-{family}": model_entry(f"{profile}--gpt-6-{family}")
                for family in ("sol", "astra", "luna")
            }
            events: list[dict] = []
            for family in ("sol", "astra", "sol"):
                events.append(
                    {"type": "turn_context", "payload": {"model": f"{profile}--gpt-6-{family}"}}
                )
                path.write_text(
                    "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
                )
                active = RESOLVER.active_model_from_session(path)
                self.assertEqual(active, f"{profile}--gpt-6-{family}")
                self.assertEqual(
                    RESOLVER.resolve_target(active, registry), f"{profile}--gpt-6-luna"
                )

    def test_latest_turn_context_model_overrides_initial_provenance(self) -> None:
        events = [
            {
                "type": "session_meta",
                "payload": {
                    "base_instructions": {
                        "provenance": {
                            "model": "alternate@example.test--gpt-6-luna"
                        }
                    }
                },
            },
            {
                "type": "turn_context",
                "payload": {"model": "alternate@example.test--gpt-6-sol"},
            },
        ]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "session.jsonl"
            path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
            self.assertEqual(
                RESOLVER.active_model_from_session(path),
                "alternate@example.test--gpt-6-sol",
            )

    def test_provenance_without_main_turn_context_fails_closed(self) -> None:
        event = {
            "type": "session_meta",
            "payload": {
                "base_instructions": {
                    "provenance": {"model": "llm-gateway--gpt-6-sol"}
                }
            },
        }
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "session.jsonl"
            path.write_text(json.dumps(event) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(
                RESOLVER.ResolutionError,
                "current main-agent model identity unavailable",
            ):
                RESOLVER.active_model_from_session(path)

    def test_cli_returns_nonzero_without_main_turn_context(self) -> None:
        session_id = "provenance-only-session"
        event = {
            "type": "session_meta",
            "payload": {
                "base_instructions": {
                    "provenance": {"model": "llm-gateway--gpt-6-sol"}
                }
            },
        }
        with tempfile.TemporaryDirectory() as temporary:
            sessions = Path(temporary) / "sessions"
            sessions.mkdir()
            (sessions / f"rollout-{session_id}.jsonl").write_text(
                json.dumps(event) + "\n", encoding="utf-8"
            )
            env = os.environ.copy()
            env.update(
                {
                    "CODEX_HOME": temporary,
                    "CODEX_SESSION_ID": session_id,
                    "CODEX_THREAD_ID": session_id,
                }
            )
            result = subprocess.run(
                [sys.executable, str(SCRIPT)],
                capture_output=True,
                check=False,
                text=True,
                env=env,
            )
        self.assertEqual(result.returncode, 2)
        self.assertIn(
            "BLOCKER: current main-agent model identity unavailable", result.stderr
        )

    def test_cli_resolves_native_main_from_mock_live_registry(self) -> None:
        session_id = "native-main-session"
        source = "gpt-6.1-sol"
        target = "gpt-6-luna"
        payload = {"models": [model_entry(source), model_entry(target)]}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sessions = root / "sessions"
            sessions.mkdir()
            (sessions / f"rollout-{session_id}.jsonl").write_text(
                json.dumps({"type": "turn_context", "payload": {"model": source}})
                + "\n",
                encoding="utf-8",
            )
            mock_codex = root / "codex-mock"
            mock_codex.write_text(
                "#!/usr/bin/env python3\n"
                "import json\n"
                f"print({json.dumps(json.dumps(payload))})\n",
                encoding="utf-8",
            )
            mock_codex.chmod(0o755)
            env = os.environ.copy()
            env.update(
                {
                    "CODEX_HOME": temporary,
                    "CODEX_SESSION_ID": session_id,
                    "CODEX_THREAD_ID": session_id,
                    "CODEX_CLI_PATH": str(mock_codex),
                }
            )
            result = subprocess.run(
                [sys.executable, str(SCRIPT)],
                capture_output=True,
                check=False,
                text=True,
                env=env,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"{target}\n")
        self.assertEqual(result.stderr, "")

    def test_newer_child_session_does_not_override_main_turn(self) -> None:
        main_id = "main-session-id"
        child_id = "newer-child-session-id"
        with tempfile.TemporaryDirectory() as temporary:
            sessions = Path(temporary) / "sessions" / "2026" / "09" / "11"
            sessions.mkdir(parents=True)
            main_path = sessions / f"rollout-{main_id}.jsonl"
            child_path = sessions / f"rollout-{child_id}.jsonl"
            main_path.write_text(
                json.dumps(
                    {
                        "type": "turn_context",
                        "payload": {
                            "model": "alternate@example.test--gpt-6-astra"
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            child_path.write_text(
                json.dumps(
                    {
                        "type": "turn_context",
                        "payload": {"model": "llm-gateway--gpt-6-luna"},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            os.utime(child_path, (child_path.stat().st_atime, child_path.stat().st_mtime + 10))
            with mock.patch.dict(os.environ, {"CODEX_HOME": temporary}):
                selected = RESOLVER.session_path(main_id)
            self.assertEqual(selected, main_path)
            self.assertEqual(
                RESOLVER.active_model_from_session(selected),
                "alternate@example.test--gpt-6-astra",
            )

    def test_newer_continuation_with_same_session_id_is_selected(self) -> None:
        main_id = "main-session-id"
        continuation_id = "continuation-turn-id"
        with tempfile.TemporaryDirectory() as temporary:
            sessions = Path(temporary) / "sessions" / "2026" / "09" / "14"
            sessions.mkdir(parents=True)
            main_path = sessions / f"rollout-{main_id}.jsonl"
            continuation_path = sessions / f"rollout-{main_id}_{continuation_id}.jsonl"
            main_path.write_text(
                json.dumps(
                    {
                        "type": "session_meta",
                        "payload": {
                            "id": main_id,
                            "session_id": main_id,
                            "timestamp": "2026-09-14T02:27:34Z",
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            continuation_path.write_text(
                json.dumps(
                    {
                        "type": "session_meta",
                        "payload": {
                            "id": main_id,
                            "session_id": main_id,
                            "timestamp": "2026-09-14T02:28:15Z",
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"CODEX_HOME": temporary}):
                self.assertEqual(RESOLVER.session_path(main_id), continuation_path)

    def test_gmail_luna_supports_max(self) -> None:
        self.assert_same_profile_luna("alternate@example.test")

    def test_qualified_profile_target_supports_max(self) -> None:
        self.assert_same_profile_luna("profile@example.test")

    def test_llm_gateway_luna_supports_max(self) -> None:
        self.assert_same_profile_luna("llm-gateway")

    def assert_same_profile_luna(self, profile: str) -> None:
        target = f"{profile}--gpt-6-luna"
        for family in ("gpt-5.6-sol", "gpt-6-sol", "gpt-6.1-sol", "gpt-6-astra"):
            with self.subTest(family=family):
                source = f"{profile}--{family}"
                registry = {source: model_entry(source), target: model_entry(target)}
                self.assertEqual(RESOLVER.resolve_target(source, registry), target)

    def test_native_sol_and_astra_families_resolve_exact_registry_slugs(self) -> None:
        target = "gpt-6-luna"
        for source in ("gpt-5.6-sol", "gpt-6-sol", "gpt-6.1-sol", "gpt-6-astra"):
            with self.subTest(source=source):
                registry = {model: model_entry(model) for model in (source, target)}
                self.assertEqual(RESOLVER.resolve_target(source, registry), target)

    def test_native_fallback_is_used_only_when_native_preference_is_absent(self) -> None:
        fallback = "gpt-5.6-luna"
        for source in ("gpt-5.6-sol", "gpt-6-sol", "gpt-6.1-sol", "gpt-6-astra"):
            with self.subTest(source=source):
                registry = {model: model_entry(model) for model in (source, fallback)}
                self.assertEqual(RESOLVER.resolve_target(source, registry), fallback)

    def test_native_luna_parent_executes_directly(self) -> None:
        for model in ("gpt-5.6-luna", "gpt-6-luna"):
            with self.subTest(model=model):
                self.assertEqual(
                    RESOLVER.resolve_target(model, {model: model_entry(model)}),
                    f"DIRECT_EXECUTION: {model}",
                )

    def test_native_and_qualified_namespaces_do_not_cross_fallback(self) -> None:
        native_source = "gpt-6.1-sol"
        qualified_source = "profile--gpt-6.1-sol"
        native_preferred = "gpt-6-luna"
        native_fallback = "gpt-5.6-luna"
        qualified_preferred = "profile--gpt-6-luna"
        qualified_fallback = "profile--gpt-5.6-luna"
        mixed_registry = {
            model: model_entry(model)
            for model in (
                native_source,
                qualified_source,
                native_fallback,
                qualified_preferred,
                native_preferred,
                qualified_fallback,
            )
        }
        self.assertEqual(
            RESOLVER.resolve_target(native_source, mixed_registry), native_preferred
        )
        self.assertEqual(
            RESOLVER.resolve_target(qualified_source, mixed_registry), qualified_preferred
        )

        with self.assertRaisesRegex(RESOLVER.ResolutionError, "native Luna targets"):
            RESOLVER.resolve_target(
                native_source,
                {
                    native_source: model_entry(native_source),
                    qualified_preferred: model_entry(qualified_preferred),
                    qualified_fallback: model_entry(qualified_fallback),
                },
            )
        with self.assertRaisesRegex(RESOLVER.ResolutionError, "same-profile Luna targets"):
            RESOLVER.resolve_target(
                qualified_source,
                {
                    qualified_source: model_entry(qualified_source),
                    native_preferred: model_entry(native_preferred),
                    native_fallback: model_entry(native_fallback),
                },
            )

    def test_native_source_must_be_exact_registry_entry(self) -> None:
        source = "gpt-6.1-sol"
        with self.assertRaisesRegex(RESOLVER.ResolutionError, "active model identity"):
            RESOLVER.resolve_target(
                source,
                {"profile--gpt-6.1-sol": model_entry("profile--gpt-6.1-sol")},
            )

    def test_malformed_model_ids_fail_closed(self) -> None:
        for model in ("", "--gpt-6-sol", "profile--", "unknown-model", "gpt-6-sol "):
            with self.subTest(model=model):
                with self.assertRaisesRegex(
                    RESOLVER.ResolutionError,
                    "active model identity is not a supported full model ID",
                ):
                    RESOLVER.model_profile(model)

    def test_falls_back_to_same_profile_gpt_5_6_luna_only_when_gpt_6_absent(self) -> None:
        for family in ("gpt-5.6-sol", "gpt-6-sol", "gpt-6.1-sol", "gpt-6-astra"):
            with self.subTest(family=family):
                source = f"profile--{family}"
                fallback = "profile--gpt-5.6-luna"
                registry = {source: model_entry(source), fallback: model_entry(fallback)}
                self.assertEqual(RESOLVER.resolve_target(source, registry), fallback)

    def test_gpt_6_luna_takes_priority_when_both_exist(self) -> None:
        source = "profile--gpt-6-astra"
        preferred = "profile--gpt-6-luna"
        fallback = "profile--gpt-5.6-luna"
        registry = {model: model_entry(model) for model in (source, preferred, fallback)}
        self.assertEqual(RESOLVER.resolve_target(source, registry), preferred)

    def test_target_without_max_fails_closed(self) -> None:
        source = "llm-gateway--gpt-6-sol"
        target = "llm-gateway--gpt-6-luna"
        registry = {
            source: model_entry(source),
            target: model_entry(target, ("low", "medium", "high", "xhigh")),
            "llm-gateway--gpt-5.6-luna": model_entry("llm-gateway--gpt-5.6-luna"),
        }
        with self.assertRaisesRegex(
            RESOLVER.ResolutionError,
            "resolved Luna model does not support required reasoning effort: max",
        ):
            RESOLVER.resolve_target(source, registry)

    def test_native_target_without_max_does_not_downgrade_to_fallback(self) -> None:
        source = "gpt-6.1-sol"
        preferred = "gpt-6-luna"
        fallback = "gpt-5.6-luna"
        registry = {
            source: model_entry(source),
            preferred: model_entry(preferred, ("low", "medium", "high", "xhigh")),
            fallback: model_entry(fallback),
        }
        with self.assertRaisesRegex(
            RESOLVER.ResolutionError,
            "resolved Luna model does not support required reasoning effort: max",
        ):
            RESOLVER.resolve_target(source, registry)

    def test_fallback_without_max_fails_closed(self) -> None:
        source = "profile--gpt-5.6-sol"
        fallback = "profile--gpt-5.6-luna"
        with self.assertRaisesRegex(RESOLVER.ResolutionError, "does not support required reasoning effort: max"):
            RESOLVER.resolve_target(source, {
                source: model_entry(source),
                fallback: model_entry(fallback, ("low", "medium", "high")),
            })

    def test_required_effort_is_max_with_no_fallback(self) -> None:
        self.assertEqual(RESOLVER.REQUIRED_REASONING_EFFORT, "max")
        self.assertFalse(
            RESOLVER.supports_required_reasoning(
                model_entry("profile--gpt-6-luna", ("low", "medium", "high"))
            )
        )

    def test_luna_parent_executes_directly_without_target_lookup(self) -> None:
        for family in ("gpt-5.6-luna", "gpt-6-luna", "gpt-7-luna"):
            with self.subTest(family=family):
                model = f"alternate@example.test--{family}"
                self.assertEqual(
                    RESOLVER.resolve_target(model, {model: model_entry(model)}),
                    f"DIRECT_EXECUTION: {model}",
                )

    def test_luna_parent_must_be_in_registry(self) -> None:
        model = "alternate@example.test--gpt-5.6-luna"
        with self.assertRaisesRegex(RESOLVER.ResolutionError, "active model identity"):
            RESOLVER.resolve_target(model, {})

    def test_luna_parent_session_route_returns_direct_execution_without_blocker(self) -> None:
        for family in ("gpt-5.6-luna", "gpt-6-luna"):
            with self.subTest(family=family), tempfile.TemporaryDirectory() as temporary:
                session_id = "luna-parent-session"
                model = f"profile--{family}"
                sessions = Path(temporary) / "sessions"
                sessions.mkdir()
                (sessions / f"rollout-{session_id}.jsonl").write_text(
                    json.dumps({"type": "turn_context", "payload": {"model": model}}) + "\n",
                    encoding="utf-8",
                )
                with mock.patch.dict(os.environ, {"CODEX_HOME": temporary, "CODEX_SESSION_ID": session_id, "CODEX_THREAD_ID": session_id}), mock.patch.object(RESOLVER, "session_path", return_value=sessions / f"rollout-{session_id}.jsonl"), mock.patch.object(RESOLVER, "live_registry", return_value={model: model_entry(model)}):
                    self.assertEqual(RESOLVER.resolve_target(RESOLVER.active_model_from_session(RESOLVER.session_path(session_id)), RESOLVER.live_registry()), f"DIRECT_EXECUTION: {model}")

    def test_unknown_or_legacy_parent_fails_closed(self) -> None:
        target = "llm-gateway--gpt-6-luna"
        registry = {target: model_entry(target)}
        for family in ("gpt-6.2-sol", "gpt-7-sol", "gpt-6-terra", "gpt-5.6-terra", "gpt-5.5"):
            with self.subTest(family=family):
                source = f"llm-gateway--{family}"
                registry[source] = model_entry(source)
                with self.assertRaisesRegex(
                    RESOLVER.ResolutionError, "unsupported main-agent model family"
                ):
                    RESOLVER.resolve_target(source, registry)

    def test_source_or_same_profile_target_must_exist_in_registry(self) -> None:
        source = "llm-gateway--gpt-6-astra"
        other_profile_target = "gmail--gpt-6-luna"
        other_profile_fallback = "gmail--gpt-5.6-luna"
        with self.assertRaisesRegex(RESOLVER.ResolutionError, "active model identity"):
            RESOLVER.resolve_target(source, {other_profile_target: model_entry(other_profile_target)})
        with self.assertRaisesRegex(RESOLVER.ResolutionError, "same-profile Luna target"):
            RESOLVER.resolve_target(
                source,
                {source: model_entry(source), other_profile_target: model_entry(other_profile_target), other_profile_fallback: model_entry(other_profile_fallback)},
            )


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from pathlib import Path

import lmstudio_backend


class StrataDiscoveryDiagnosticsTests(unittest.TestCase):
    def test_reports_exact_required_missing_components(self):
        rows = [{
            "id": "qwen4-35b-a3b-compact",
            "component_status": "missing_or_invalid",
            "source_config": r"C:\\Strata\\install\\strata-qwen4-35b-a3b-compact.json",
            "missing": [
                {"part": "engine", "file": "strata.exe", "status": "missing"},
                {"part": "tokenizer/vocab", "file": "vocab.json", "status": "missing"},
            ],
            "issue_codes": ["COMPONENT_MISSING", "COMPONENT_MISSING"],
        }]
        lines = lmstudio_backend.unavailable_model_diagnostics(rows)
        output = "\\n".join(lines)
        self.assertIn("qwen4-35b-a3b-compact", output)
        self.assertIn("engine: missing (strata.exe)", output)
        self.assertIn("tokenizer/vocab: missing (vocab.json)", output)
        self.assertIn("issue codes:", output)

    def test_uses_inspect_command_when_strata_supplies_no_missing_list(self):
        lines = lmstudio_backend.unavailable_model_diagnostics([{
            "id": "test-model",
            "component_status": "invalid",
            "error": "run config is invalid",
        }])
        self.assertTrue(any("strata models inspect test-model --output json" in line for line in lines))

    def test_ignores_present_model_rows(self):
        self.assertEqual(
            lmstudio_backend.unavailable_model_diagnostics([
                {"id": "ok-model", "component_status": "present"}
            ]),
            [],
        )


class StrataCliWindowsTests(unittest.TestCase):
    def test_finds_standard_terminal_cmd_outside_stale_path(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "Strata"
            bin_dir = root / "terminal" / "current" / "bin"
            bin_dir.mkdir(parents=True)
            wrapper = bin_dir / "strata.cmd"
            wrapper.write_text("@echo off\\r\\n", encoding="ascii")
            with mock.patch.object(lmstudio_backend.shutil, "which", return_value=None):
                found = lmstudio_backend.strata_cli_exe(
                    environ={"LOCALAPPDATA": folder},
                    windows=True,
                )
            self.assertEqual(found, str(wrapper))

    def test_strata_data_dir_override_is_searched_before_local_appdata(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "custom-data"
            bin_dir = root / "terminal" / "current" / "bin"
            bin_dir.mkdir(parents=True)
            wrapper = bin_dir / "strata.cmd"
            wrapper.write_text("@echo off\\r\\n", encoding="ascii")
            with mock.patch.object(lmstudio_backend.shutil, "which", return_value=None):
                found = lmstudio_backend.strata_cli_exe(
                    environ={"STRATA_DATA_DIR": str(root), "LOCALAPPDATA": str(Path(folder) / "other")},
                    windows=True,
                )
            self.assertEqual(found, str(wrapper))

    def test_cmd_launcher_is_run_through_cmd_exe(self):
        command = lmstudio_backend.strata_cli_command(
            r"C:\\Users\\Example\\Strata\\strata.cmd",
            ["models", "list", "--installed", "--output", "json"],
            windows=True,
            environ={"COMSPEC": r"C:\\Windows\\System32\\cmd.exe"},
        )
        self.assertEqual(command[:3], [r"C:\\Windows\\System32\\cmd.exe", "/d", "/c"])
        self.assertIn("strata.cmd", command[3])
        self.assertIn("models", command[3])

    def test_native_executable_does_not_use_cmd_wrapper(self):
        command = lmstudio_backend.strata_cli_command(
            r"C:\\Strata\\strata.exe",
            ["serve", "--profile", "C:\\Models\\strata-qwen.json"],
            windows=True,
        )
        self.assertEqual(command[0], r"C:\\Strata\\strata.exe")
        self.assertEqual(command[1:3], ["serve", "--profile"])


class BackendManifestPathTests(unittest.TestCase):
    def test_resolves_prism_nested_server_from_runtime_manifest(self):
        with tempfile.TemporaryDirectory() as folder:
            backend = Path(folder)
            prism = backend / "prism"
            prism.mkdir()
            server = prism / "llama-server.exe"
            server.write_bytes(b"server-binary")
            relative, resolved = lmstudio_backend.backend_server_executable(
                backend,
                {"engine_protocol_server": {
                    "runtime_kind": "llama-server",
                    "executable_relative_path": "prism/llama-server.exe",
                }},
            )
            self.assertEqual(relative, "prism/llama-server.exe")
            self.assertEqual(resolved, server)

    def test_normalizes_windows_manifest_separators(self):
        with tempfile.TemporaryDirectory() as folder:
            backend = Path(folder)
            prism = backend / "prism"
            prism.mkdir()
            server = prism / "llama-server.exe"
            server.write_bytes(b"server-binary")
            relative, resolved = lmstudio_backend.backend_server_executable(
                backend,
                {"engine_protocol_server": {
                    "executable_relative_path": r"prism\llama-server.exe",
                }},
            )
            self.assertEqual(relative, "prism/llama-server.exe")
            self.assertEqual(resolved, server)

    def test_rejects_parent_directory_traversal(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(SystemExit):
                lmstudio_backend.backend_server_executable(
                    Path(folder),
                    {"engine_protocol_server": {
                        "executable_relative_path": "../outside/llama-server.exe",
                    }},
                )

    def test_rejects_absolute_windows_executable_path(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(SystemExit):
                lmstudio_backend.backend_server_executable(
                    Path(folder),
                    {"engine_protocol_server": {
                        "executable_relative_path": r"C:\outside\llama-server.exe",
                    }},
                )

    def test_reports_missing_manifest_executable(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(SystemExit):
                lmstudio_backend.backend_server_executable(
                    Path(folder),
                    {"engine_protocol_server": {
                        "executable_relative_path": "prism/llama-server.exe",
                    }},
                )


    def test_nested_runtime_copy_is_idempotent_and_prunes_stale_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source_backend = root / "source-runtime"
            source_prism = source_backend / "prism"
            destination_backend = root / "bridge-runtime"
            source_prism.mkdir(parents=True)
            server = source_prism / "llama-server.exe"
            library = source_prism / "ggml-cuda.dll"
            server.write_bytes(b"server")
            library.write_bytes(b"library")

            lmstudio_backend.sync_runtime_subdirectory(source_prism, source_backend, destination_backend)
            target_server = destination_backend / "prism" / server.name
            target_library = destination_backend / "prism" / library.name
            self.assertTrue(target_server.is_file())
            self.assertTrue(target_library.is_file())
            self.assertTrue(__import__("os").path.samefile(server, target_server))

            stale = destination_backend / "prism" / "old-runtime.dll"
            stale.write_bytes(b"stale")
            lmstudio_backend.sync_runtime_subdirectory(source_prism, source_backend, destination_backend)
            self.assertTrue(__import__("os").path.samefile(server, target_server))
            self.assertFalse(stale.exists())

    def test_nested_runtime_copy_rejects_source_outside_backend(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaises(SystemExit):
                lmstudio_backend.sync_runtime_subdirectory(
                    root / "outside",
                    root / "runtime",
                    root / "destination",
                )


if __name__ == "__main__":
    unittest.main()

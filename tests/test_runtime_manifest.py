import tempfile
import unittest
from pathlib import Path

import lmstudio_backend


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


if __name__ == "__main__":
    unittest.main()

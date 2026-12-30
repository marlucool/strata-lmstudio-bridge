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

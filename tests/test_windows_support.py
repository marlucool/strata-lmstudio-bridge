import unittest
from bridge.windows_support import is_process_running, is_strata_process, parse_listener_pid, same_file_path, startup_authorized

class WindowsSupportTests(unittest.TestCase):
    def test_startup_gate_accepts_only_launcher_release_byte(self):
        self.assertTrue(startup_authorized(bytes((1,))))
        self.assertFalse(startup_authorized(b"\\x01"))
        self.assertFalse(startup_authorized(b"\\\\x01"))
        self.assertFalse(startup_authorized(bytes((0,))))

    def test_ipv4_listener(self):
        output = " TCP 127.0.0.1:8080 0.0.0.0:0 LISTENING 4412\n"
        self.assertEqual(parse_listener_pid(output, 8080), 4412)

    def test_ipv6_listener(self):
        output = " TCP [::1]:8090 [::]:0 LISTENING 9012\n"
        self.assertEqual(parse_listener_pid(output, 8090), 9012)

    def test_ignores_other_states_and_ports(self):
        output = (" TCP 127.0.0.1:8080 127.0.0.1:6000 ESTABLISHED 4412\n"
                  " TCP 127.0.0.1:8081 0.0.0.0:0 LISTENING 4413\n")
        self.assertIsNone(parse_listener_pid(output, 8080))

    def test_ignores_unparseable_lines(self):
        self.assertIsNone(parse_listener_pid("not netstat output", 8080))

    def test_strata_identity_is_conservative(self):
        self.assertTrue(is_strata_process('"C:\\Strata\\strata.exe" serve --profile "C:\\models\\strata-qwen.json"'))
        self.assertFalse(is_strata_process('"C:\\Other\\server.exe" --port 8080'))

    def test_process_liveness_does_not_terminate_running_process(self):
        import subprocess
        import sys
        import time
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertTrue(is_process_running(child.pid))
        finally:
            child.terminate()
            child.wait(timeout=10)
        self.assertFalse(is_process_running(child.pid))

    def test_same_file_path_recognises_hard_links(self):
        import os
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.gguf"
            linked = Path(folder) / "linked.gguf"
            source.write_bytes(b"model-shard")
            try:
                os.link(source, linked)
            except OSError as exc:
                self.skipTest(f"hard links unavailable in test environment: {exc}")
            self.assertTrue(same_file_path(str(source), str(linked)))

class OwnedModelFileCleanupTests(unittest.TestCase):
    def _create_owned_model(self, root):
        import os
        import lmstudio_backend
        from pathlib import Path

        home = Path(root) / "lmstudio"
        source_dir = Path(root) / "strata"
        folder = home / "models" / "strata" / "test-model"
        folder.mkdir(parents=True)
        source_dir.mkdir()
        source = source_dir / "model.gguf"
        target = folder / "model.gguf"
        source.write_bytes(b"example model")
        try:
            os.link(source, target)
        except OSError as exc:
            self.skipTest(f"hard links unavailable in test environment: {exc}")
        stat = target.stat()
        model = {
            "name": "test-model",
            "gguf": str(source),
            "owned_files": [{"name": "model.gguf", "device": int(stat.st_dev), "inode": int(stat.st_ino)}],
        }
        return lmstudio_backend, home, source, target, model

    def test_cleanup_removes_owned_link_after_source_is_deleted(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            backend, home, source, target, model = self._create_owned_model(root)
            source.unlink()
            backend.remove_owned_model_files(home, [model])
            self.assertFalse(target.exists())

    def test_install_cleanup_preserves_a_link_still_in_desired_inventory(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            backend, home, source, target, model = self._create_owned_model(root)
            desired = [{"name": "test-model", "gguf": str(source)}]
            backend.remove_owned_model_files(home, [model], keep_models=desired)
            self.assertTrue(target.exists())
            self.assertTrue(os.path.samefile(source, target))

class SignalCompatibilityTests(unittest.TestCase):
    def test_windows_signal_set_does_not_require_sighup(self):
        from types import SimpleNamespace
        from bridge.windows_support import shutdown_signal_numbers
        fake = SimpleNamespace(SIGTERM=15, SIGINT=2, SIGBREAK=21)
        self.assertEqual(shutdown_signal_numbers(fake), (15, 2, 21))

    def test_duplicate_signal_values_are_removed(self):
        from types import SimpleNamespace
        from bridge.windows_support import shutdown_signal_numbers
        fake = SimpleNamespace(SIGTERM=15, SIGINT=2, SIGBREAK=15)
        self.assertEqual(shutdown_signal_numbers(fake), (15, 2))

if __name__ == "__main__":
    unittest.main()

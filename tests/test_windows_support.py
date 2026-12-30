import unittest
from bridge.windows_support import is_process_running, is_strata_process, parse_listener_pid, same_file_path

class WindowsSupportTests(unittest.TestCase):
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

if __name__ == "__main__":
    unittest.main()
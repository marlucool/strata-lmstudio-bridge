import unittest
from bridge.windows_support import is_strata_process, parse_listener_pid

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

if __name__ == "__main__":
    unittest.main()
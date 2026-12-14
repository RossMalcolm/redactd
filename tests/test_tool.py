import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ["REDACTD_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from redactd import cli, paths  # noqa: E402
from redactd.proxy.redact import Recent, Redactor  # noqa: E402

SECRET = "Qz7pLm94xTvb2kkR8sWd"


def body(text):
    result = {"type": "tool_result", "tool_use_id": "t1", "content": text}
    return json.dumps({"messages": [{"role": "user", "content": [result]}]}).encode()


def find_secret(text, command=None):
    i = text.find(SECRET)
    return [] if i < 0 else [(i, i + len(SECRET))]


class Tool(unittest.TestCase):
    def test_recent_keeps_only_the_newest(self):
        r = Recent(2)
        for k in "abc":
            r[k] = k
        self.assertEqual(list(r), ["b", "c"])

    def test_redactor_runs_the_guard_in_process(self):
        new, stats = Redactor(guard=find_secret).body(body(f"password={SECRET} and more text"))
        self.assertNotIn(SECRET, new.decode())
        self.assertEqual((stats["redacted"], stats["status"]), (1, "ok"))

    def test_a_failing_guard_withholds_the_output(self):
        def broken(text, command=None):
            raise RuntimeError("model failed")
        new, stats = Redactor(guard=broken).body(body(f"password={SECRET} and more text"))
        self.assertNotIn(SECRET, new.decode())
        self.assertNotEqual(stats["status"], "ok")

    def test_environment_points_at_localhost_and_keeps_public_authorities(self):
        env = cli.environment(8377)
        self.assertEqual(env["HTTPS_PROXY"], "http://127.0.0.1:8377")
        self.assertEqual(env["SSL_CERT_FILE"], str(paths.BUNDLE))   # the bundle, not our certificate alone
        self.assertEqual(env["NODE_EXTRA_CA_CERTS"], str(paths.CA))

    def test_apply(self):
        self.assertEqual(cli.apply("a secret b", [(2, 8)]), "a [REDACTED] b")

    def test_not_running_without_a_pid_file(self):
        self.assertIsNone(cli.pid())


class Addon(unittest.TestCase):
    def setUp(self):
        try:
            from redactd.daemon import Guard, Stats
        except ImportError:
            self.skipTest("mitmproxy is not installed")
        paths.HOME.mkdir(parents=True, exist_ok=True)
        self.guard = Guard(Redactor(guard=find_secret), Stats(8377, "redact"))

    def flow(self, host, text):
        sent = {}
        request = SimpleNamespace(pretty_host=host, get_content=lambda strict=False: body(text),
                                  set_content=lambda new: sent.update(body=new))
        return SimpleNamespace(request=request, response=None), sent

    def test_only_provider_hosts_are_guarded(self):
        self.assertTrue(self.guard.guarded("api.anthropic.com"))
        self.assertFalse(self.guard.guarded("example.com"))
        self.assertFalse(self.guard.guarded("api.anthropic.com.example.com"))

    def test_request_to_a_provider_is_redacted_and_counted(self):
        flow, sent = self.flow("api.anthropic.com", f"password={SECRET} and more text")
        asyncio.run(self.guard.request(flow))
        self.assertNotIn(SECRET, sent["body"].decode())
        self.assertEqual(json.loads(paths.STATS.read_text())["redacted"], 1)

    def test_request_to_another_host_is_left_alone(self):
        flow, sent = self.flow("example.com", f"password={SECRET} and more text")
        asyncio.run(self.guard.request(flow))
        self.assertEqual(sent, {})


if __name__ == "__main__":
    unittest.main()

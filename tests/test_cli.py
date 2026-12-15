import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from build_cli import smoke_test
from bump_release import plan


def rpc(binary, *messages, timeout=20):
    """Send JSON-RPC lines to plugin mode and return responses keyed by id."""
    data = "".join(json.dumps(m) + "\n" for m in messages).encode()
    result = subprocess.run([str(binary)], input=data, capture_output=True, timeout=timeout)
    replies = [json.loads(line) for line in result.stdout.decode().splitlines() if line.strip()]
    return result, {r["id"]: r for r in replies}


class TabularisCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("TEST_CLI_LANGUAGE") == "none":
            raise unittest.SkipTest("native CLI execution explicitly disabled")
        cls.temp = tempfile.TemporaryDirectory(prefix="tabularis-4d test ")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.binary = Path(cls.temp.name) / ("tabularis-4d.exe" if os.name == "nt" else "tabularis-4d")
        subprocess.run(["go", "build", "-o", str(cls.binary), "."], cwd=ROOT / "cli",
                       check=True, capture_output=True, timeout=180)
        cls.version = json.loads((ROOT / "template.json").read_text())["version"]

    def test_version(self):
        result = subprocess.run([str(self.binary), "--version"], check=True, capture_output=True, timeout=10)
        self.assertEqual(result.stdout, b'{"protocol":1,"version":"0.1.10"}\n')

    def test_native_contract(self):
        smoke_test(self.binary, self.version, ROOT / "tests/cli-contract.json")

    def test_destination_version_surfaces(self):
        _, changes = plan(ROOT, self.version, "miyako/tabularis-4d")
        self.assertEqual(changes, {})

    def test_bump_rewrites_every_version_surface(self):
        # A bump must leave no stale version behind (Build 0.1.2 failed on
        # host feature cases that still expected the old --version output).
        config, changes = plan(ROOT, "98.76.54", "miyako/tabularis-4d")
        contract = json.loads(changes["tests/host/contract.json"])
        for case in contract["feature"]["cases"]:
            self.assertIn('"version":"98.76.54"', case["stdout"])
            self.assertEqual(case["value"]["version"], "98.76.54")
        for relative, text in changes.items():
            self.assertNotIn('"version":"' + self.version + '"', text.replace('": "', '":"'), relative)

    def test_manifest_version_matches(self):
        manifest = json.loads((ROOT / "plugin/.tabularium").read_text())
        self.assertEqual(manifest["version"], self.version)
        self.assertEqual(manifest["executable"], "tabularis-4d")

    def test_plugin_exits_on_eof(self):
        result, replies = rpc(self.binary)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(replies, {})

    def test_plugin_protocol_errors(self):
        params = {"params": {"driver": "fourd", "host": "127.0.0.1", "port": 1, "username": "u", "password": ""}}
        result, replies = rpc(
            self.binary,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"settings": {"use_sql_server": False}}},
            {"jsonrpc": "2.0", "id": 2, "method": "no_such_method", "params": params},
            {"jsonrpc": "2.0", "method": "cancel", "params": {"id": 2}},
            {"jsonrpc": "2.0", "id": 3, "method": "test_connection", "params": params},
            {"jsonrpc": "2.0", "id": 4, "method": "get_schemas", "params": params},
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(set(replies), {1, 2, 3, 4}, "notifications must not be answered")
        self.assertIsNone(replies[1]["result"])
        self.assertEqual(replies[2]["error"]["code"], -32601)
        self.assertIn("Method not found", replies[2]["error"]["message"])
        self.assertIn("neither the 4D SQL server nor the 4D bridge", replies[3]["error"]["message"])
        self.assertEqual(replies[4]["result"], [])

    def test_bridge_requires_hello(self):
        result = subprocess.run([str(self.binary), "bridge", "--listen", "127.0.0.1:0"],
                                input=b'{"kind":"hello","protocol":1,"token":"short"}\n',
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["kind"], "failed")

    def test_bridge_ready_then_eof(self):
        result = subprocess.run([str(self.binary), "bridge", "--listen", "127.0.0.1:0"],
                                input=b'{"kind":"hello","protocol":1,"token":"0123456789abcdef"}\n',
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        ready = json.loads(result.stdout.splitlines()[0])
        self.assertEqual(ready["kind"], "ready")
        self.assertGreater(ready["port"], 0)


if __name__ == "__main__":
    unittest.main()

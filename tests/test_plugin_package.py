"""Tabularis plugin ZIPs are packaged from verified native builds and checked before publication."""
import io
import json
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import build_provenance
import package_plugin
import release_assets
import test_release_assets

PLATFORM_TARGETS = dict(package_plugin.PLATFORMS)


class PluginFixture:
    """Adds a Tabularis manifest and three synthetic native builds to a release fixture."""

    def install(self, root, revision):
        self.root, self.revision = root, revision
        cli = json.loads((root / "template.json").read_text())["cli"]
        self.cli = cli
        self.manifest = {"id": "example", "name": "Example", "version": "0.1.0", "kind": "driver",
                         "executable": cli, "capabilities": {}}
        (root / "plugin").mkdir(exist_ok=True)
        self.write_manifest()
        (root / "LICENSE").write_text("MIT\n")
        (root / "cli/licenses").mkdir(parents=True, exist_ok=True)
        (root / "cli/licenses/Go-LICENSE.txt").write_text("BSD\n")
        self.binaries = {}
        for target in release_assets.TARGETS:
            executable = root / "build" / target / (cli + (".exe" if target.startswith("windows") else ""))
            executable.parent.mkdir(parents=True, exist_ok=True)
            executable.write_bytes(b"synthetic " + target.encode())
            with patch.object(build_provenance, "commit", return_value=revision):
                status = build_provenance.record(root, target, executable, True, {"go": "test"})
            self.binaries[target] = status["binary_sha256"]

    def write_manifest(self):
        (self.root / package_plugin.MANIFEST).write_text(json.dumps(self.manifest))

    def package(self, out=None):
        with patch.object(package_plugin, "commit", return_value=self.revision), patch.object(
                build_provenance, "commit", return_value=self.revision):
            return package_plugin.package(self.root, out)


class PackagePluginTests(unittest.TestCase):
    def setUp(self):
        release = test_release_assets.ReleaseAssetsTests("test_unsigned_exact_bytes_and_complete_contract_pass_without_secrets")
        release.setUp()
        self.addCleanup(release.doCleanups)
        self.release = release
        self.root = release.root
        self.fixture = PluginFixture()
        self.fixture.install(self.root, release.revision)
        self.out = self.root / "plugin-out"

    def verify(self, binaries=None):
        return package_plugin.verify(self.root, self.out, self.fixture.revision, binaries or self.fixture.binaries)

    def test_flat_zips_with_executable_mode_and_evidence(self):
        evidence = self.fixture.package(self.out)
        self.assertEqual([a["platform"] for a in evidence["assets"]], ["darwin-arm64", "darwin-x64", "win-x64"])
        for asset in evidence["assets"]:
            with zipfile.ZipFile(self.out / asset["path"]) as archive:
                executable = self.fixture.cli + (".exe" if asset["platform"] == "win-x64" else "")
                self.assertEqual(sorted(archive.namelist()),
                                 sorted([".tabularium", executable, "LICENSE", "licenses/Go-LICENSE.txt"]))
                self.assertEqual((archive.getinfo(executable).external_attr >> 16) & 0o777, 0o755)
                self.assertEqual(json.loads(archive.read(".tabularium"))["version"], "0.1.0")
            self.assertEqual(asset["binary_sha256"], self.fixture.binaries[PLATFORM_TARGETS[asset["platform"]]])
        self.assertEqual((self.out / "default.tabularium").read_bytes(),
                         (self.root / package_plugin.MANIFEST).read_bytes())
        names = [path.name for path in self.verify()]
        self.assertEqual(names[-2:], ["default.tabularium", "example-cli-plugin.json"])

    def test_packaging_is_deterministic(self):
        first = self.fixture.package(self.out)
        second = self.fixture.package(self.root / "again")
        self.assertEqual([a["sha256"] for a in first["assets"]], [a["sha256"] for a in second["assets"]])

    def test_manifest_must_match_version_and_cli(self):
        for field, value, message in (("version", "0.2.0", "version"), ("executable", "other", "executable"),
                                      ("kind", "theme", "kind")):
            original = dict(self.fixture.manifest)
            self.fixture.manifest[field] = value
            self.fixture.write_manifest()
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                self.fixture.package(self.out)
            self.fixture.manifest = original
            self.fixture.write_manifest()

    def test_stale_or_missing_native_build_is_refused(self):
        binary = self.root / "build/windows-x64" / (self.fixture.cli + ".exe")
        binary.write_bytes(b"rebuilt elsewhere")
        with self.assertRaisesRegex(ValueError, "stale or mixed-source"):
            self.fixture.package(self.out)
        binary.unlink()
        with self.assertRaisesRegex(ValueError, "missing native build"):
            self.fixture.package(self.out)

    def test_tampered_unaccepted_or_incomplete_assets_fail_verification(self):
        self.fixture.package(self.out)
        with self.assertRaisesRegex(ValueError, "accepted native build"):
            self.verify({**self.fixture.binaries, "macos-x64": "0" * 64})
        archive = self.out / "example-cli-plugin-darwin-x64.zip"
        original = archive.read_bytes()
        archive.write_bytes(original + b"x")
        with self.assertRaisesRegex(ValueError, "differs from its evidence"):
            self.verify()
        archive.write_bytes(original)
        (self.out / "default.tabularium").write_text("{}")
        with self.assertRaisesRegex(ValueError, "default.tabularium"):
            self.verify()
        (self.out / "default.tabularium").unlink()
        with self.assertRaises(ValueError):
            self.verify()

    def test_wrong_revision_or_changed_manifest_fail_verification(self):
        self.fixture.package(self.out)
        with self.assertRaisesRegex(ValueError, "release source"):
            package_plugin.verify(self.root, self.out, "b" * 40, self.fixture.binaries)
        self.fixture.manifest["description"] = "changed after packaging"
        self.fixture.write_manifest()
        with self.assertRaisesRegex(ValueError, "release source"):
            self.verify()

    def test_executable_mode_is_checked(self):
        self.fixture.package(self.out)
        evidence_path = self.out / "example-cli-plugin.json"
        evidence = json.loads(evidence_path.read_text())
        asset = evidence["assets"][0]
        path = self.out / asset["path"]
        with zipfile.ZipFile(path) as archive:
            entries = [(info, archive.read(info)) for info in archive.infolist()]
        for info, _ in entries:
            if info.filename == self.fixture.cli:
                info.external_attr = (0o100644) << 16
        data = package_plugin.build_zip(entries)
        path.write_bytes(data)
        asset.update(bytes=len(data), sha256=package_plugin.sha256(data))
        evidence_path.write_text(json.dumps(evidence))
        with self.assertRaisesRegex(ValueError, "0755"):
            self.verify()


def universal(slices):
    """A minimal fat Mach-O holding the given {target: bytes} slices."""
    header = struct.pack(">II", 0xCAFEBABE, len(slices))
    offset, body, entries = 4096, b"", b""
    for target, data in slices.items():
        entries += struct.pack(">iiIII", package_plugin.MACOS_CPU_TYPES[target], 0, offset + len(body), len(data), 12)
        body += data
    return (header + entries).ljust(offset, b"\0") + body


class SignedMacOSPluginTests(unittest.TestCase):
    """Apple-signed releases ship the signed universal CLI's slices in the macOS plugin ZIPs."""

    SLICES = {"macos-x64": b"signed x86_64 slice", "macos-arm64": b"signed arm64 slice"}

    def setUp(self):
        release = test_release_assets.ReleaseAssetsTests("test_unsigned_exact_bytes_and_complete_contract_pass_without_secrets")
        release.setUp()
        self.addCleanup(release.doCleanups)
        self.root = release.root
        self.fixture = PluginFixture()
        self.fixture.install(self.root, release.revision)
        self.dist = self.root / "dist"
        self.repository = json.loads((self.root / "template.json").read_text())["repository"]
        self.write_component(universal(self.SLICES))
        (self.dist / (self.repository + "-signing.json")).write_text('{"schema":1}')
        self.checked = []

    def write_component(self, cli_bytes):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(f"{self.repository}.4dbase/Contents/Resources/bin/macOS/{self.fixture.cli}", cli_bytes)
        (self.dist / (self.repository + ".zip")).write_bytes(buffer.getvalue())

    def package(self, verify_signature=None):
        def record(data, target):
            self.checked.append((target, data))
        with patch.object(package_plugin, "commit", return_value=self.fixture.revision), patch.object(
                build_provenance, "commit", return_value=self.fixture.revision):
            return package_plugin.package(self.root, None, verify_signature or record)

    def verify(self, apple_signing=True):
        return package_plugin.verify(self.root, self.dist, self.fixture.revision, self.fixture.binaries,
                                     apple_signing)

    def test_macos_zips_carry_the_codesign_checked_signed_slices(self):
        evidence = self.package()
        self.assertEqual(sorted(self.checked), sorted((t, d) for t, d in self.SLICES.items()))
        for platform, target in package_plugin.PLATFORMS:
            with zipfile.ZipFile(self.dist / f"{self.fixture.cli}-plugin-{platform}.zip") as archive:
                executable = archive.read(self.fixture.cli + (".exe" if platform == "win-x64" else ""))
            expected = self.SLICES.get(target, b"synthetic " + target.encode())
            self.assertEqual(executable, expected)
        binding = evidence["macos_signing"]
        self.assertEqual([item["target"] for item in binding["slices"]], ["macos-arm64", "macos-x64"])
        for item in binding["slices"]:
            self.assertEqual(item["original_sha256"], self.fixture.binaries[item["target"]])
        self.assertEqual(len(self.verify()), 5)

    def test_signing_binding_must_match_policy_and_the_accepted_component(self):
        self.package()
        with self.assertRaisesRegex(ValueError, "must not carry a macOS plugin signing binding"):
            self.verify(apple_signing=False)
        self.write_component(universal({"macos-x64": b"other x86_64", "macos-arm64": b"other arm64"}))
        with self.assertRaisesRegex(ValueError, "does not match the accepted component"):
            self.verify()

    def test_unsigned_plugin_cannot_satisfy_a_signed_release(self):
        (self.dist / (self.repository + "-signing.json")).unlink()
        self.package()
        self.assertEqual(self.checked, [])
        (self.dist / (self.repository + "-signing.json")).write_text('{"schema":1}')
        with self.assertRaisesRegex(ValueError, "requires the Tabularis plugin macos_signing binding"):
            self.verify()

    def test_codesign_failure_blocks_packaging(self):
        def reject(data, target):
            raise ValueError("signed " + target + " slice failed codesign verification")
        with self.assertRaisesRegex(ValueError, "failed codesign verification"):
            self.package(reject)
        self.assertFalse((self.dist / f"{self.fixture.cli}-plugin.json").exists())
        with patch.object(package_plugin.host_platform, "system", return_value="Linux"), \
                self.assertRaisesRegex(ValueError, "requires macOS codesign"):
            package_plugin.codesign_verify(b"x", "macos-arm64")

    def test_universal_parsing_rejects_thin_or_incomplete_binaries(self):
        with self.assertRaisesRegex(ValueError, "not a universal"):
            package_plugin.fat_slices(b"\xcf\xfa\xed\xfe" + b"\0" * 32)
        with self.assertRaisesRegex(ValueError, "exactly the x86_64 and arm64"):
            package_plugin.fat_slices(universal({"macos-arm64": b"only arm64"}))
        self.assertEqual(package_plugin.fat_slices(universal(self.SLICES)), self.SLICES)


class PluginReleaseTests(unittest.TestCase):
    """release_assets publishes the plugin only after verifying it against accepted builds."""

    def setUp(self):
        self.release = test_release_assets.ReleaseAssetsTests("test_unsigned_exact_bytes_and_complete_contract_pass_without_secrets")
        self.release.setUp()
        self.addCleanup(self.release.doCleanups)
        self.root = self.release.root
        self.fixture = PluginFixture()
        self.fixture.install(self.root, self.release.revision)
        for target, digest in self.fixture.binaries.items():
            details = self.release.report["steps"]["cli_test_" + target]["details"]
            details.update(binary_sha256=digest, source_sha256=release_assets.source_digest(self.root))
        self.release.save()

    def test_unsigned_release_includes_verified_plugin_assets(self):
        self.fixture.package()
        names = [path.name for path in self.release.verify()]
        self.assertEqual(names, [
            "example-component.zip", "example-cli-plugin-darwin-arm64.zip", "example-cli-plugin-darwin-x64.zip",
            "example-cli-plugin-win-x64.zip", "default.tabularium", "example-cli-plugin.json",
            "example-component.acceptance.json"])

    def test_missing_plugin_or_extra_file_blocks_release(self):
        with self.assertRaisesRegex(ValueError, "plugin evidence is missing"):
            self.release.verify()
        self.fixture.package()
        (self.root / "dist/stray.zip").write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "unvalidated assets"):
            self.release.verify()

    def test_plugin_binary_must_be_the_accepted_build(self):
        self.fixture.package()
        self.release.report["steps"]["cli_test_macos-arm64"]["details"]["binary_sha256"] = "0" * 64
        self.release.save()
        with self.assertRaisesRegex(ValueError, "accepted native build"):
            self.release.verify()

    def test_release_notes_mention_the_plugin(self):
        self.fixture.package()
        with patch.object(release_assets, "commit", return_value=self.release.revision), patch.object(
                release_assets, "verify_tag"), patch.object(release_assets.subprocess, "run") as run:
            release_assets.publish(self.root, "owner/example-component", "0.1.0", self.release.revision)
        arguments = run.call_args.args[0]
        self.assertIn(str(self.root / "dist/example-cli-plugin-win-x64.zip"), arguments)
        self.assertIn("Tabularis driver", arguments[arguments.index("--notes") + 1])


class RepositoryPluginTests(unittest.TestCase):
    def test_repository_manifest_matches_cli_and_version(self):
        _, manifest, cli = package_plugin._settings(ROOT)
        self.assertEqual((manifest["id"], cli), ("fourd", "tabularis-4d"))

    def test_workflows_package_the_plugin(self):
        build = (ROOT / ".github/workflows/build.yml").read_text()
        packaging = build.index("scripts/package_plugin.py")
        self.assertLess(build.index("--require-apple-signing\n"), packaging)
        self.assertLess(packaging, build.index("name: compiled-release"))
        for path in ("dist/*-plugin.json", "dist/default.tabularium"):
            self.assertIn(path, build)
        self.assertIn("scripts/package_plugin.py --root . --out build/plugin-dist",
                      (ROOT / ".github/workflows/ci.yml").read_text())


if __name__ == "__main__":
    unittest.main()

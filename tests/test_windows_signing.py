"""Central Windows Authenticode evidence and staging use fabricated fixtures only."""
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import build_provenance
import test_release_assets
import verify_signed_windows_artifact as verifier
import windows_signing


def synthetic_pe(payload=b"payload"):
    result = bytearray(128)
    result[:2] = b"MZ"
    struct.pack_into("<I", result, 0x3C, 64)
    result[64:68] = b"PE\0\0"
    struct.pack_into("<H", result, 68, 0x8664)
    struct.pack_into("<H", result, 88, 0x20B)
    return bytes(result) + payload


def digest(data):
    return hashlib.sha256(data).hexdigest()


def evidence(commit, original_sha256, signed_sha256, caller=None):
    return {
        "schema_version": 1,
        "source": {
            "repository": verifier.REPOSITORY, "repository_id": verifier.REPOSITORY_ID,
            "owner_id": verifier.OWNER_ID,
            "workflow_ref": caller or verifier.CALLER_WORKFLOWS[0],
            "service_workflow_ref": verifier.CENTRAL_WORKFLOW,
            "ref": "refs/heads/main", "event": "workflow_dispatch",
            "commit": commit, "run_id": "123", "run_attempt": "1",
            "artifact_id": "111", "artifact_sha256": "sha256:" + "c" * 64,
            "policy_ref": verifier.CENTRAL_POLICY, "policy_sha": "b" * 40,
        },
        "files": [{"path": verifier.EXECUTABLE,
                   "original_sha256": original_sha256, "signed_sha256": signed_sha256,
                   "signature": {"valid": True, "timestamped": True,
                                 "subject": verifier.PUBLISHER_SUBJECT,
                                 "profile_eku": verifier.PROFILE_EKU,
                                 "signer_root_sha256": verifier.SIGNER_ROOT_SHA256,
                                 "timestamp_root_sha256": verifier.TIMESTAMP_ROOT_SHA256}}],
    }


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.commit = "a" * 40
        self.valid = evidence(self.commit, "d" * 64, "e" * 64)

    def test_valid_evidence_is_accepted_for_every_allowlisted_caller(self):
        for caller in verifier.CALLER_WORKFLOWS:
            with self.subTest(caller=caller):
                result = verifier.verify_evidence(
                    evidence(self.commit, "d" * 64, "e" * 64, caller),
                    caller_workflow_ref=caller, commit=self.commit)
                self.assertEqual(result["source"]["workflow_ref"], caller)

    def test_run_and_artifact_bindings_are_enforced_when_supplied(self):
        verifier.verify_evidence(self.valid, caller_workflow_ref=verifier.CALLER_WORKFLOWS[0],
                                 commit=self.commit, artifact_id="111",
                                 artifact_digest="sha256:" + "c" * 64,
                                 run_id="123", run_attempt="1")
        with self.assertRaisesRegex(ValueError, "expected caller, run, policy"):
            verifier.verify_evidence(self.valid, caller_workflow_ref=verifier.CALLER_WORKFLOWS[0],
                                     commit=self.commit, artifact_id="222",
                                     artifact_digest="sha256:" + "c" * 64)

    def test_identity_signature_and_hash_tampering_fails_closed(self):
        mutations = (
            lambda e: e["source"].update(repository="other/example"),
            lambda e: e["source"].update(repository_id="999"),
            lambda e: e["source"].update(owner_id="999"),
            lambda e: e["source"].update(workflow_ref=verifier.CALLER_WORKFLOWS[1] + "x"),
            lambda e: e["source"].update(service_workflow_ref="other@0000"),
            lambda e: e["source"].update(ref="refs/heads/dev"),
            lambda e: e["source"].update(event="push"),
            lambda e: e["source"].update(commit="b" * 40),
            lambda e: e["source"].update(policy_ref="other@main"),
            lambda e: e["source"].update(policy_sha="short"),
            lambda e: e.update(schema_version=2),
            lambda e: e["files"][0]["signature"].update(valid=False),
            lambda e: e["files"][0]["signature"].update(timestamped=False),
            lambda e: e["files"][0]["signature"].update(subject="CN=Attacker"),
            lambda e: e["files"][0]["signature"].update(profile_eku="1.2.3"),
            lambda e: e["files"][0]["signature"].update(signer_root_sha256="0" * 64),
            lambda e: e["files"][0]["signature"].update(timestamp_root_sha256="0" * 64),
            lambda e: e["files"][0].update(path="other.exe"),
            lambda e: e["files"].append(dict(e["files"][0])),
        )
        for mutation in mutations:
            broken = json.loads(json.dumps(self.valid))
            mutation(broken)
            with self.subTest(), self.assertRaises(ValueError):
                verifier.verify_evidence(broken, caller_workflow_ref=verifier.CALLER_WORKFLOWS[0],
                                         commit=self.commit)


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        self.commit = "a" * 40
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.original = synthetic_pe(b"unsigned")
        self.signed = synthetic_pe(b"signed-by-central")
        self.original_sha = digest(self.original)
        self.signed_sha = digest(self.signed)
        self.counter = 0

    def write(self, evidence_object=None, original=None, signed=None, extra=None, link=False):
        self.counter += 1
        self.artifact = Path(self.temporary.name) / ("windows-signed-" + str(self.counter))
        self.artifact.mkdir(parents=True)
        (self.artifact / "original").mkdir()
        (self.artifact / "signed").mkdir()
        (self.artifact / "evidence.json").write_text(
            json.dumps(evidence_object or evidence(self.commit, self.original_sha, self.signed_sha)))
        (self.artifact / "original" / verifier.EXECUTABLE).write_bytes(
            self.original if original is None else original)
        (self.artifact / "signed" / verifier.EXECUTABLE).write_bytes(
            self.signed if signed is None else signed)
        if extra:
            (self.artifact / extra).write_bytes(b"extra")
        if link:
            (self.artifact / "original" / "link.exe").symlink_to(verifier.EXECUTABLE)

    def verify(self):
        return verifier.verify_artifact_files(
            self.artifact, caller_workflow_ref=verifier.CALLER_WORKFLOWS[0], commit=self.commit)

    def test_exact_layout_and_hash_binding_pass(self):
        self.write()
        result = self.verify()
        self.assertEqual(result["files"][0]["signed_sha256"], self.signed_sha)

    def test_layout_symlink_and_hash_tampering_fail(self):
        self.write(extra="extra.txt")
        with self.assertRaisesRegex(ValueError, "unexpected file layout"):
            self.verify()
        self.write(link=True)
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            self.verify()
        self.write(evidence_object=evidence(self.commit, self.signed_sha, self.original_sha))
        with self.assertRaisesRegex(ValueError, "failed verification"):
            self.verify()
        self.write(signed=self.original,
                   evidence_object=evidence(self.commit, self.original_sha, self.original_sha))
        with self.assertRaisesRegex(ValueError, "failed verification"):
            self.verify()
        self.write(original=b"not a PE")
        with self.assertRaisesRegex(ValueError, "failed verification"):
            self.verify()


class StageTests(unittest.TestCase):
    def setUp(self):
        release = test_release_assets.ReleaseAssetsTests(
            "test_unsigned_exact_bytes_and_complete_contract_pass_without_secrets")
        release.setUp()
        self.addCleanup(release.doCleanups)
        self.root = release.root
        self.revision = release.revision
        cli = json.loads((self.root / "template.json").read_text())["cli"]
        self.executable = cli + ".exe"
        # Replace the synthetic Windows build with a PE-shaped fixture and
        # re-record its provenance manifest.
        unsigned = self.root / "build" / "windows-x64" / self.executable
        unsigned.parent.mkdir(parents=True, exist_ok=True)
        unsigned.write_bytes(synthetic_pe(b"windows-payload"))
        with patch.object(build_provenance, "commit", return_value=self.revision):
            self.manifest = build_provenance.record(
                self.root, "windows-x64", unsigned, True, {"go": "test"})
        self.unsigned_sha = self.manifest["binary_sha256"]
        self.signed_bytes = synthetic_pe(b"signed-by-central")
        self.signed_sha = digest(self.signed_bytes)

    def artifact(self):
        directory = self.root / "windows-signed"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "original").mkdir(exist_ok=True)
        (directory / "signed").mkdir(exist_ok=True)
        return directory

    def signing_env(self):
        from contextlib import contextmanager

        @contextmanager
        def environment():
            with patch.object(verifier, "EXECUTABLE", self.executable), patch.object(
                    windows_signing, "EXECUTABLE", self.executable), patch.dict(
                    os.environ, {"GITHUB_WORKFLOW_REF": verifier.CALLER_WORKFLOWS[0]}), patch.object(
                    windows_signing, "commit", return_value=self.revision), patch.object(
                    build_provenance, "commit", return_value=self.revision):
                yield
        return environment()

    def stage(self, directory=None, signed=None, evidence_object=None, original=None):
        directory = directory or self.artifact()
        with self.signing_env():
            if evidence_object is None:
                evidence_object = evidence(self.revision, self.unsigned_sha, self.signed_sha)
            evidence_object["files"][0]["path"] = self.executable
            (directory / "evidence.json").write_text(json.dumps(evidence_object))
            (directory / "original" / self.executable).write_bytes(
                original if original is not None else
                (self.root / "build" / "windows-x64" / self.executable).read_bytes())
            (directory / "signed" / self.executable).write_bytes(
                self.signed_bytes if signed is None else signed)
            return windows_signing.stage(self.root, directory)

    def accepted(self):
        with self.signing_env():
            return windows_signing.accepted(self.root, self.executable[:-4])

    def test_unsigned_default_until_a_complete_pair_is_staged(self):
        effective = self.accepted()
        self.assertFalse(effective["signed"])
        self.assertEqual(effective["binary_sha256"], self.unsigned_sha)
        summary = self.stage()
        self.assertEqual(summary["original_sha256"], self.unsigned_sha)
        self.assertEqual(summary["signed_sha256"], self.signed_sha)
        self.assertEqual(summary["caller_workflow_ref"], verifier.CALLER_WORKFLOWS[0])
        self.assertEqual(summary["central_workflow_ref"], verifier.CENTRAL_WORKFLOW)
        effective = self.accepted()
        self.assertTrue(effective["signed"])
        self.assertEqual(effective["binary_sha256"], self.signed_sha)
        self.assertEqual(windows_signing.signed_summary(effective), {
            "original_sha256": self.unsigned_sha, "signed_sha256": self.signed_sha,
            "evidence_sha256": summary["evidence_sha256"],
            "central_workflow_ref": verifier.CENTRAL_WORKFLOW})

    def test_partial_pair_and_tampering_fail_closed(self):
        self.stage()
        evidence_file = (self.root / "build" / "windows-x64" /
                         (self.executable + windows_signing.EVIDENCE_SUFFIX))
        signed_file = evidence_file.with_name(self.executable + windows_signing.SIGNED_SUFFIX)
        evidence_file.unlink()
        with self.assertRaisesRegex(ValueError, "incomplete signed Windows staging"):
            self.accepted()
        restored = evidence(self.revision, self.unsigned_sha, self.signed_sha)
        restored["files"][0]["path"] = self.executable
        evidence_file.write_text(json.dumps(restored))
        signed_file.write_bytes(signed_file.read_bytes() + b"x")
        with self.assertRaisesRegex(ValueError, "differs from its evidence"):
            self.accepted()
        signed_file.write_bytes(self.signed_bytes)
        tampered = evidence(self.revision, "d" * 64, self.signed_sha,
                            caller=verifier.CALLER_WORKFLOWS[0])
        tampered["files"][0]["path"] = self.executable
        evidence_file.write_text(json.dumps(tampered))
        with self.assertRaisesRegex(ValueError, "does not bind the recorded native build manifest"):
            self.accepted()

    def test_stage_rejects_foreign_original_bytes_and_bad_caller(self):
        foreign = synthetic_pe(b"other-build")
        with self.assertRaisesRegex(ValueError, "original bytes differ"):
            self.stage(original=foreign,
                       evidence_object=evidence(self.revision, digest(foreign), self.signed_sha))
        with self.assertRaisesRegex(ValueError, "expected caller, run, policy"):
            self.stage(evidence_object=evidence(
                self.revision, self.unsigned_sha, self.signed_sha,
                caller="other/repo/.github/workflows/build.yml@refs/heads/main"))

    def test_assembly_stages_effective_binary_and_refuses_stale_evidence(self):
        destination = self.root / "assembled"
        with self.signing_env():
            windows_signing.stage_windows_assembly(
                self.root, destination, {"cli": self.executable[:-4]})
            assembled = destination / "Windows" / self.executable
            self.assertEqual(assembled.read_bytes(),
                             (self.root / "build" / "windows-x64" / self.executable).read_bytes())
            stale = destination / "Windows" / (self.executable + windows_signing.EVIDENCE_SUFFIX)
            self.assertFalse(stale.exists())
            stale.write_bytes(b"stale")
            with self.assertRaisesRegex(ValueError, "stale signing evidence"):
                windows_signing.stage_windows_assembly(
                    self.root, destination, {"cli": self.executable[:-4]})
        self.stage()
        with self.signing_env():
            effective = windows_signing.stage_windows_assembly(
                self.root, destination, {"cli": self.executable[:-4]})
            self.assertTrue(effective["signed"])
            self.assertEqual((destination / "Windows" / self.executable).read_bytes(),
                             self.signed_bytes)
            self.assertGreater((destination / "Windows" / (
                self.executable + windows_signing.EVIDENCE_SUFFIX)).stat().st_size, 0)

    def test_stage_command_requires_repository_and_existing_directory(self):
        # GitHub Actions always sets GITHUB_REPOSITORY; clear it explicitly so
        # the first assertion is environment-independent.
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "GITHUB_REPOSITORY"):
                windows_signing.stage_command(self.root, self.root / "missing")
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "owner/example-component"}):
            with self.assertRaisesRegex(ValueError, "directory is missing"):
                windows_signing.stage_command(self.root, self.root / "missing")


class VerifierMainTests(unittest.TestCase):
    def setUp(self):
        release = test_release_assets.ReleaseAssetsTests(
            "test_unsigned_exact_bytes_and_complete_contract_pass_without_secrets")
        release.setUp()
        self.addCleanup(release.doCleanups)
        self.root = release.root
        self.revision = release.revision
        cli = json.loads((self.root / "template.json").read_text())["cli"]
        self.executable = cli + ".exe"
        unsigned = self.root / "build" / "windows-x64" / self.executable
        unsigned.parent.mkdir(parents=True, exist_ok=True)
        unsigned.write_bytes(synthetic_pe(b"unsigned"))
        self.unsigned_sha = digest(unsigned.read_bytes())
        self.signed_bytes = synthetic_pe(b"signed-by-central")
        self.directory = self.root / "windows-signed"
        self.directory.mkdir()
        (self.directory / "original").mkdir()
        (self.directory / "signed").mkdir()
        staged_evidence = evidence(self.revision, self.unsigned_sha, digest(self.signed_bytes))
        staged_evidence["files"][0]["path"] = self.executable
        (self.directory / "evidence.json").write_text(json.dumps(staged_evidence))
        (self.directory / "original" / self.executable).write_bytes(unsigned.read_bytes())
        (self.directory / "signed" / self.executable).write_bytes(self.signed_bytes)
        self.environ = {
            "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": self.revision,
            "SIGNED_ARTIFACT_ID": "789", "SIGNED_ARTIFACT_DIGEST": "sha256:" + "f" * 64,
            "UNSIGNED_ARTIFACT_ID": "111", "UNSIGNED_ARTIFACT_DIGEST": "sha256:" + "c" * 64,
            "GITHUB_WORKFLOW_REF": verifier.CALLER_WORKFLOWS[0],
            "GITHUB_REPOSITORY": verifier.REPOSITORY, "GITHUB_REF": "refs/heads/main",
            "GH_TOKEN": "token", "GITHUB_API_URL": "https://api.github.com",
        }
        self.run = {"id": "123", "run_attempt": 1, "event": "workflow_dispatch",
                    "path": ".github/workflows/build.yml", "head_branch": "main",
                    "head_sha": self.revision, "repository": {"id": 1478512806}}
        self.artifact = {"id": "789", "expired": False, "name": "windows-signed-123-1",
                         "digest": "sha256:" + "f" * 64,
                         "workflow_run": {"id": "123", "head_sha": self.revision,
                                          "repository_id": 1478512806}}

    def fake_api(self):
        calls = []

        def fake_get_json(api_url, token, endpoint):
            calls.append(endpoint)
            return self.artifact if "/artifacts/" in endpoint else self.run

        return fake_get_json, calls

    def main(self, environ=None):
        fake_get_json, calls = self.fake_api()
        with patch.dict(os.environ, environ if environ is not None else self.environ,
                        clear=True), patch.object(
                verifier, "EXECUTABLE", self.executable), patch.object(
                verifier, "_get_json", side_effect=fake_get_json), patch.object(
                sys, "argv", ["verify_signed_windows_artifact.py", str(self.directory)]):
            code = verifier.main()
        return code, calls

    def test_main_verifies_run_artifact_and_files(self):
        code, calls = self.main()
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].endswith("/actions/runs/123"))
        self.assertTrue(calls[1].endswith("/artifacts/789"))

    def test_main_fails_closed_on_environment_and_metadata_mismatches(self):
        environ = dict(self.environ)
        environ["GITHUB_WORKFLOW_REF"] = "other/repo/.github/workflows/build.yml@refs/heads/main"
        self.assertEqual(self.main(environ)[0], 1)
        environ = dict(self.environ)
        environ["GITHUB_REF"] = "refs/heads/dev"
        self.assertEqual(self.main(environ)[0], 1)
        self.artifact["name"] = "windows-signed-999-1"
        self.assertEqual(self.main()[0], 1)
        self.artifact["name"] = "windows-signed-123-1"
        self.artifact["expired"] = True
        self.assertEqual(self.main()[0], 1)
        self.artifact["expired"] = False
        self.assertEqual(self.main({"GITHUB_REPOSITORY": verifier.REPOSITORY})[0], 1)


class PluginSigningTests(unittest.TestCase):
    """The plugin ZIP ships the signed Windows executable with a re-binding summary."""

    def setUp(self):
        release = test_release_assets.ReleaseAssetsTests(
            "test_unsigned_exact_bytes_and_complete_contract_pass_without_secrets")
        release.setUp()
        self.addCleanup(release.doCleanups)
        self.release = release
        self.root = release.root
        self.revision = release.revision
        import test_plugin_package
        import release_assets
        self.plugin = test_plugin_package.PluginFixture()
        self.plugin.install(self.root, self.revision)
        # Re-record the Windows build with PE-shaped bytes so the central
        # artifact verification accepts the fabricated original.
        unsigned = self.root / "build" / "windows-x64" / (self.plugin.cli + ".exe")
        unsigned.write_bytes(synthetic_pe(b"windows-payload"))
        with patch.object(build_provenance, "commit", return_value=self.revision):
            self.plugin.binaries["windows-x64"] = build_provenance.record(
                self.root, "windows-x64", unsigned, True, {"go": "test"})["binary_sha256"]
        self.unsigned_sha = self.plugin.binaries["windows-x64"]
        self.signed_bytes = synthetic_pe(b"signed-by-central")
        self.signed_sha = digest(self.signed_bytes)
        self.out = self.root / "plugin-out"
        for target, binary in self.plugin.binaries.items():
            details = self.release.report["steps"]["cli_test_" + target]["details"]
            details.update(binary_sha256=binary, source_sha256=release_assets.source_digest(self.root))
        self.release.save()

    def stage(self):
        directory = self.root / "windows-signed"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "original").mkdir(exist_ok=True)
        (directory / "signed").mkdir(exist_ok=True)
        executable = self.plugin.cli + ".exe"
        staged = evidence(self.revision, self.unsigned_sha, self.signed_sha)
        staged["files"][0]["path"] = executable
        (directory / "evidence.json").write_text(json.dumps(staged))
        (directory / "original" / executable).write_bytes(
            (self.root / "build" / "windows-x64" / executable).read_bytes())
        (directory / "signed" / executable).write_bytes(self.signed_bytes)
        with patch.object(verifier, "EXECUTABLE", executable), patch.object(
                windows_signing, "EXECUTABLE", executable), patch.dict(
                os.environ, {"GITHUB_WORKFLOW_REF": verifier.CALLER_WORKFLOWS[0]}), patch.object(
                windows_signing, "commit", return_value=self.revision), patch.object(
                build_provenance, "commit", return_value=self.revision):
            return windows_signing.stage(self.root, directory)

    def package(self, out="plugin-out"):
        executable = self.plugin.cli + ".exe"
        with patch.object(verifier, "EXECUTABLE", executable), patch.dict(
                os.environ, {"GITHUB_WORKFLOW_REF": verifier.CALLER_WORKFLOWS[0]}), patch.object(
                windows_signing, "commit", return_value=self.revision), patch.object(
                build_provenance, "commit", return_value=self.revision):
            return self.plugin.package(self.root / out if isinstance(out, str) else out)

    def verify(self):
        import package_plugin
        return package_plugin.verify(self.root, self.out, self.revision, self.plugin.binaries)

    def release_verify(self):
        return self.release.verify()

    def test_release_acceptance_crosschecks_windows_signing(self):
        self.package(out=None)
        self.release_verify()
        self.stage()
        packaged = self.package(out=None)
        with self.assertRaisesRegex(ValueError, "disagree about Windows signing"):
            self.release_verify()
        self.release.report["steps"]["windows_signing"] = {
            "status": "passed", "details": packaged["windows_signing"]}
        self.release.save()
        self.release_verify()
        tampered = dict(packaged["windows_signing"], evidence_sha256="z" * 64)
        self.release.report["steps"]["windows_signing"] = {"status": "passed", "details": tampered}
        self.release.save()
        with self.assertRaisesRegex(ValueError, "disagree about Windows signing"):
            self.release_verify()

    def test_signed_windows_asset_carries_a_rebinding_summary(self):
        self.stage()
        packaged = self.package()
        executable = self.plugin.cli + ".exe"
        win = next(a for a in packaged["assets"] if a["target"] == "windows-x64")
        self.assertEqual(win["binary_sha256"], self.signed_sha)
        self.assertEqual(packaged["windows_signing"]["signed_sha256"], self.signed_sha)
        self.assertEqual(packaged["windows_signing"]["original_sha256"], self.unsigned_sha)
        with zipfile.ZipFile(self.out / win["path"]) as archive:
            self.assertEqual(archive.read(executable), self.signed_bytes)
        self.verify()

    def test_unsigned_packaging_and_summary_tampering_fail_closed(self):
        packaged = self.package()
        self.assertNotIn("windows_signing", packaged)
        self.verify()
        self.stage()
        packaged = self.package()
        self.assertIn("windows_signing", packaged)
        packaged["windows_signing"]["signed_sha256"] = "0" * 64
        (self.out / (self.plugin.cli + "-plugin.json")).write_text(json.dumps(packaged))
        with self.assertRaisesRegex(ValueError, "not a verified binding"):
            self.verify()
        packaged["windows_signing"] = {
            "original_sha256": self.unsigned_sha, "signed_sha256": self.signed_sha,
            "evidence_sha256": "z" * 64, "central_workflow_ref": "other@0000"}
        (self.out / (self.plugin.cli + "-plugin.json")).write_text(json.dumps(packaged))
        with self.assertRaisesRegex(ValueError, "not a verified binding"):
            self.verify()


class WorkflowVerifierEnvTests(unittest.TestCase):
    """Every workflow step that runs the verifier must supply its artifact bindings."""

    REQUIRED = ("SIGNED_ARTIFACT_ID", "SIGNED_ARTIFACT_DIGEST",
                "UNSIGNED_ARTIFACT_ID", "UNSIGNED_ARTIFACT_DIGEST", "GH_TOKEN")

    def test_verifier_steps_receive_artifact_bindings(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        checked = 0
        for name in ("build.yml", "windows-signing.yml"):
            workflow = yaml.safe_load((ROOT / ".github/workflows" / name).read_text())
            for job_name, job in workflow["jobs"].items():
                for step in job.get("steps", []):
                    if "verify_signed_windows_artifact.py" not in str(step.get("run", "")):
                        continue
                    checked += 1
                    env = {**job.get("env", {}), **step.get("env", {})}
                    missing = [key for key in self.REQUIRED if key not in env]
                    self.assertEqual(missing, [], f"{name}:{job_name}")
                    needs = job.get("needs", [])
                    needs = [needs] if isinstance(needs, str) else needs
                    for key in self.REQUIRED[:4]:
                        value = str(env[key])
                        if "needs." in value:
                            dependency = value.split("needs.", 1)[1].split(".", 1)[0]
                            self.assertIn(dependency, needs, f"{name}:{job_name}:{key}")
        self.assertEqual(checked, 2)


if __name__ == "__main__":
    unittest.main()

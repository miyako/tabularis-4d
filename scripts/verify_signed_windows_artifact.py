#!/usr/bin/env python3
"""Verify the exact central Windows signing artifact before packaging or release.

    python scripts/verify_signed_windows_artifact.py build/windows-signed

The Windows CLI is Authenticode-signed by the central
`miyako/4d-windows-signing` service through its pinned reusable workflow. The
service returns an artifact holding `evidence.json` plus the original and
signed executables. This helper verifies the artifact layout, the evidence's
caller/run/policy identity against this repository and the current workflow
run, and the original-to-signed Authenticode binding before anything signed is
staged for packaging. It performs read-only GitHub API checks with the
workflow token; it never signs, publishes or mutates policy.
"""

import hashlib
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

REPOSITORY = "miyako/tabularis-4d"
REPOSITORY_ID = "1478512806"
OWNER_ID = "1725068"
CALLER_WORKFLOWS = (
    "miyako/tabularis-4d/.github/workflows/build.yml@refs/heads/main",
    "miyako/tabularis-4d/.github/workflows/windows-signing.yml@refs/heads/main",
)
CENTRAL_WORKFLOW = (
    "miyako/4d-windows-signing/.github/workflows/sign-windows.yml"
    "@64b109de5473650452815bffe045dc2006abfaf4"
)
CENTRAL_POLICY = "miyako/4d-windows-signing@refs/heads/main"
PUBLISHER_SUBJECT = (
    "CN=株式会社フォーディー・ジャパン, O=株式会社フォーディー・ジャパン, "
    "L=渋谷区, S=Tokyo-to, C=JP"
)
PROFILE_EKU = "1.3.6.1.4.1.311.97.463203905.194164305.189419576.777365369"
SIGNER_ROOT_SHA256 = "5367f20c7ade0e2bca790915056d086b720c33c1fa2a2661acf787e3292e1270"
TIMESTAMP_ROOT_SHA256 = SIGNER_ROOT_SHA256
EXECUTABLE = "tabularis-4d.exe"


def _fail(message):
    raise ValueError(message)


def _normalize_digest(value):
    match = re.fullmatch(r"(?:sha256:)?([0-9a-fA-F]{64})", str(value or ""))
    if match is None:
        _fail("SHA-256 digest is missing or malformed")
    return match.group(1).lower()


def _get_json(api_url, token, endpoint):
    request = urllib.request.Request(
        api_url.rstrip("/") + endpoint,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def _verify_run(run, expected):
    if not isinstance(run, dict) or not isinstance(run.get("repository"), dict):
        _fail("GitHub run metadata is malformed")
    if (
        str(run.get("id")) != expected["run_id"]
        or run.get("run_attempt") != int(expected["run_attempt"])
        or run.get("event") != "workflow_dispatch"
        or run.get("path") != ".github/workflows/" + expected["workflow_name"]
        or run.get("head_branch") != "main"
        or run.get("head_sha") != expected["head_sha"]
        or str((run.get("repository") or {}).get("id")) != REPOSITORY_ID
    ):
        _fail("Current run is not the expected manual main dispatch run")


def _verify_artifact_metadata(artifact, expected):
    if not isinstance(artifact, dict) or not isinstance(
        artifact.get("workflow_run"), dict
    ):
        _fail("Signed artifact metadata is malformed")
    workflow_run = artifact.get("workflow_run") or {}
    if (
        str(artifact.get("id")) != expected["artifact_id"]
        or artifact.get("expired")
        or artifact.get("name")
        != f"windows-signed-{expected['run_id']}-{expected['run_attempt']}"
        or _normalize_digest(artifact.get("digest"))
        != _normalize_digest(expected["artifact_digest"])
        or str(workflow_run.get("id")) != expected["run_id"]
        or workflow_run.get("head_sha") != expected["head_sha"]
        or str(workflow_run.get("repository_id")) != REPOSITORY_ID
    ):
        _fail("Signed artifact metadata does not match this run and reusable-workflow output")


def _is_pe(data):
    if len(data) < 64 or data[:2] != b"MZ":
        return False
    offset = int.from_bytes(data[0x3C:0x40], "little")
    if offset + 26 > len(data) or data[offset:offset + 4] != b"PE\0\0":
        return False
    machine = int.from_bytes(data[offset + 4:offset + 6], "little")
    optional_magic = int.from_bytes(data[offset + 24:offset + 26], "little")
    return machine == 0x8664 and optional_magic == 0x20B


def verify_evidence(evidence, *, caller_workflow_ref, commit, artifact_id=None,
                    artifact_digest=None, run_id=None, run_attempt=None):
    """Validate the parsed central evidence object against this repository.

    `caller_workflow_ref` must be the exact allowlisted caller workflow ref of
    the signing run and `commit` its checked-out SHA. When the optional run
    and artifact bindings are supplied they must also match the evidence.
    """
    if not isinstance(evidence, dict) or not isinstance(evidence.get("source"), dict):
        _fail("Central evidence source metadata is malformed")
    source = evidence["source"]
    if caller_workflow_ref not in CALLER_WORKFLOWS:
        _fail("Caller workflow is not the allowlisted main signing workflow")
    checks = [
        evidence.get("schema_version") != 1,
        source.get("repository") != REPOSITORY,
        str(source.get("repository_id")) != REPOSITORY_ID,
        str(source.get("owner_id")) != OWNER_ID,
        source.get("workflow_ref") != caller_workflow_ref,
        source.get("service_workflow_ref") != CENTRAL_WORKFLOW,
        source.get("ref") != "refs/heads/main",
        source.get("event") != "workflow_dispatch",
        source.get("commit") != commit,
        source.get("policy_ref") != CENTRAL_POLICY,
        not re.fullmatch(r"[0-9a-f]{40}", str(source.get("policy_sha", ""))),
    ]
    if artifact_id is not None:
        checks += [
            str(source.get("artifact_id")) != str(artifact_id),
            _normalize_digest(source.get("artifact_sha256"))
            != _normalize_digest(artifact_digest),
        ]
    if run_id is not None:
        checks += [
            str(source.get("run_id")) != str(run_id),
            str(source.get("run_attempt")) != str(run_attempt),
        ]
    if any(checks):
        _fail("Central evidence does not bind the expected caller, run, policy or unsigned artifact")

    files = evidence.get("files")
    if not isinstance(files, list) or len(files) != 1:
        _fail("Central evidence does not contain exactly one approved PE file")
    item = files[0]
    if not isinstance(item, dict) or not isinstance(item.get("signature"), dict):
        _fail("Central PE signature evidence is malformed")
    if item.get("path") != EXECUTABLE:
        _fail("Central evidence names an unexpected executable")
    signature = item["signature"]
    if (
        signature.get("valid") is not True
        or signature.get("timestamped") is not True
        or signature.get("subject") != PUBLISHER_SUBJECT
        or signature.get("profile_eku") != PROFILE_EKU
        or str(signature.get("signer_root_sha256", "")).lower() != SIGNER_ROOT_SHA256
        or str(signature.get("timestamp_root_sha256", "")).lower() != TIMESTAMP_ROOT_SHA256
    ):
        _fail("Central Authenticode signature evidence does not match the pinned publisher profile")
    return evidence


def verify_artifact_files(root, *, caller_workflow_ref, commit, artifact_id=None,
                          artifact_digest=None, run_id=None, run_attempt=None):
    """Verify the downloaded signed artifact directory and return the evidence."""
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        _fail("Signed artifact download directory is missing")
    if any(path.is_symlink() for path in root.rglob("*")):
        _fail("Signed artifact contains a symbolic link")
    actual = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
    if actual != {"evidence.json", "original/" + EXECUTABLE, "signed/" + EXECUTABLE}:
        _fail(f"Signed artifact has an unexpected file layout: {sorted(actual)}")

    evidence = json.loads((root / "evidence.json").read_text(encoding="utf-8"))
    verify_evidence(
        evidence, caller_workflow_ref=caller_workflow_ref, commit=commit,
        artifact_id=artifact_id, artifact_digest=artifact_digest,
        run_id=run_id, run_attempt=run_attempt)

    item = evidence["files"][0]
    original = (root / "original" / EXECUTABLE).read_bytes()
    signed = (root / "signed" / EXECUTABLE).read_bytes()
    original_hash = hashlib.sha256(original).hexdigest()
    signed_hash = hashlib.sha256(signed).hexdigest()
    if (
        not _is_pe(original)
        or not _is_pe(signed)
        or _normalize_digest(item.get("original_sha256")) != original_hash
        or _normalize_digest(item.get("signed_sha256")) != signed_hash
        or original_hash == signed_hash
    ):
        _fail("Signed executable bytes or central Authenticode evidence failed verification")
    return evidence


def main():
    try:
        expected = {
            "run_id": os.environ["GITHUB_RUN_ID"],
            "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
            "head_sha": os.environ["GITHUB_SHA"],
            "artifact_id": os.environ["SIGNED_ARTIFACT_ID"],
            "artifact_digest": os.environ["SIGNED_ARTIFACT_DIGEST"],
            "unsigned_artifact_id": os.environ["UNSIGNED_ARTIFACT_ID"],
            "unsigned_artifact_digest": os.environ["UNSIGNED_ARTIFACT_DIGEST"],
        }
        workflow_ref = os.environ["GITHUB_WORKFLOW_REF"]
        if workflow_ref not in CALLER_WORKFLOWS:
            _fail("Workflow is not running from an allowlisted main signing workflow")
        expected["workflow_name"] = workflow_ref.split("/.github/workflows/", 1)[1].split("@", 1)[0]
        if os.environ.get("GITHUB_REPOSITORY") != REPOSITORY:
            _fail("Workflow is running in an unexpected repository")
        if os.environ.get("GITHUB_REF") != "refs/heads/main":
            _fail("Signing verification requires the main branch")
        token = os.environ["GH_TOKEN"]
        api_url = os.environ["GITHUB_API_URL"]
        run = _get_json(
            api_url, token, f"/repos/{REPOSITORY}/actions/runs/{expected['run_id']}")
        _verify_run(run, expected)
        artifact = _get_json(
            api_url, token,
            f"/repos/{REPOSITORY}/actions/artifacts/{expected['artifact_id']}")
        _verify_artifact_metadata(artifact, expected)
        evidence = verify_artifact_files(
            sys.argv[1],
            caller_workflow_ref=workflow_ref,
            commit=expected["head_sha"],
            artifact_id=expected["unsigned_artifact_id"],
            artifact_digest=expected["unsigned_artifact_digest"],
            run_id=expected["run_id"],
            run_attempt=expected["run_attempt"])
        item = evidence["files"][0]
        print(
            "Verified signed Windows executable:",
            f"sha256={item['signed_sha256']}",
            f"publisher={item['signature']['subject']}",
            f"policy={evidence['source']['policy_sha']}",
        )
    except (KeyError, OSError, ValueError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

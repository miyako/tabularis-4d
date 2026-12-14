#!/usr/bin/env python3
"""Stage and resolve the centrally Authenticode-signed Windows CLI.

The unsigned `build/windows-x64/tabularis-4d.exe` and its
`build-manifest.json` remain the untouched provenance record of the native
build. The central `miyako/4d-windows-signing` service returns an artifact
with `evidence.json`, `original/tabularis-4d.exe` and
`signed/tabularis-4d.exe`. `stage()` verifies that artifact against the
unsigned build and writes, beside the unsigned executable:

    tabularis-4d.exe.signed                  the signed bytes
    tabularis-4d.exe.signing-evidence.json   the central evidence, byte-identical

`accepted()` then resolves the effective Windows binary for packaging: the
signed executable when a complete, verified staged pair exists, otherwise the
unsigned build. Neither the unsigned executable nor its build manifest is
ever modified; signing adds a verified original-to-signed chain on top.
"""

import hashlib
import json
import os
from pathlib import Path

from build_provenance import commit, verify as verify_build
from verify_signed_windows_artifact import (
    CENTRAL_WORKFLOW,
    EXECUTABLE,
    verify_artifact_files,
    verify_evidence,
)

SIGNED_SUFFIX = ".signed"
EVIDENCE_SUFFIX = ".signing-evidence.json"


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _guard(path):
    path = Path(path)
    if any(item.is_symlink() for item in (path, *path.parents)):
        raise ValueError("signing paths must not traverse symlinks: " + str(path))
    return path


def _caller_ref():
    return os.environ.get("GITHUB_WORKFLOW_REF", "")


def stage(root, directory, *, caller_workflow_ref=None):
    """Verify the downloaded central artifact and stage the signed pair."""
    root = Path(root).resolve()
    from ci_config import load_config
    config = load_config(root, initialized=True)
    executable = config["cli"] + ".exe"
    if executable != EXECUTABLE:
        raise ValueError("central signing policy is bound to a different executable name")
    unsigned = _guard(root / "build" / "windows-x64" / executable)
    manifest = verify_build(root, "windows-x64", unsigned)
    directory = _guard(directory)
    caller_workflow_ref = caller_workflow_ref or _caller_ref()
    evidence = verify_artifact_files(
        directory, caller_workflow_ref=caller_workflow_ref, commit=commit(root))
    original = (directory / "original" / executable).read_bytes()
    signed = (directory / "signed" / executable).read_bytes()
    evidence_bytes = (directory / "evidence.json").read_bytes()
    if original != unsigned.read_bytes():
        raise ValueError("central evidence original bytes differ from the unsigned native build")
    if manifest["binary_sha256"] != evidence["files"][0]["original_sha256"]:
        raise ValueError("central evidence does not bind the recorded native build manifest")
    staged_signed = _guard(unsigned.with_name(executable + SIGNED_SUFFIX))
    staged_evidence = _guard(unsigned.with_name(executable + EVIDENCE_SUFFIX))
    staged_signed.write_bytes(signed)
    staged_evidence.write_bytes(evidence_bytes)
    return {"original_sha256": manifest["binary_sha256"],
            "signed_sha256": _sha256(signed),
            "evidence_sha256": _sha256(evidence_bytes),
            "caller_workflow_ref": caller_workflow_ref,
            "central_workflow_ref": CENTRAL_WORKFLOW}


def stage_command(root, directory):
    """CLI entry point for `ci_config.py stage-signed-windows`."""
    if not os.environ.get("GITHUB_REPOSITORY"):
        raise ValueError("GITHUB_REPOSITORY is required for signed staging")
    directory = _guard(directory)
    if not directory.is_dir():
        raise ValueError("downloaded signing artifact directory is missing: " + str(directory))
    return stage(root, directory)


def accepted(root, cli=None):
    """Resolve the effective Windows executable and its signing evidence.

    Returns a dict with `signed`, `binary` (path to the effective executable),
    `binary_sha256` and, when signed, `evidence_path`, `evidence_bytes` and
    the parsed `evidence`. A partial staged pair is rejected instead of
    silently falling back to the unsigned build.
    """
    root = Path(root).resolve()
    if cli is None:
        from ci_config import load_config
        cli = load_config(root, initialized=True)["cli"]
    unsigned = _guard(root / "build" / "windows-x64" / (cli + ".exe"))
    signed = unsigned.with_name(unsigned.name + SIGNED_SUFFIX)
    evidence_file = unsigned.with_name(unsigned.name + EVIDENCE_SUFFIX)
    staged = (signed.is_file(), evidence_file.is_file())
    if staged == (False, False):
        manifest = verify_build(root, "windows-x64", unsigned)
        return {"signed": False, "binary": unsigned,
                "binary_sha256": manifest["binary_sha256"]}
    if staged != (True, True):
        raise ValueError("incomplete signed Windows staging: both "
                         + signed.name + " and " + evidence_file.name + " are required")
    manifest = verify_build(root, "windows-x64", unsigned)
    evidence = json.loads(_guard(evidence_file).read_text(encoding="utf-8"))
    verify_evidence(evidence, caller_workflow_ref=_caller_ref(), commit=commit(root))
    signed_bytes = _guard(signed).read_bytes()
    if manifest["binary_sha256"] != evidence["files"][0]["original_sha256"]:
        raise ValueError("staged evidence does not bind the recorded native build manifest")
    if evidence["files"][0]["signed_sha256"] != _sha256(signed_bytes):
        raise ValueError("staged signed executable differs from its evidence")
    return {"signed": True, "binary": signed, "binary_sha256": _sha256(signed_bytes),
            "evidence_path": evidence_file, "evidence_bytes": _guard(evidence_file).read_bytes(),
            "evidence": evidence}


def stage_windows_assembly(root, destination, config):
    """Copy the effective Windows executable (and evidence) into Resources."""
    windows = destination / "Windows" / (config["cli"] + ".exe")
    windows.parent.mkdir(parents=True, exist_ok=True)
    evidence_target = destination / "Windows" / (config["cli"] + ".exe" + EVIDENCE_SUFFIX)
    effective = accepted(root, config["cli"])
    windows.write_bytes(effective["binary"].read_bytes())
    windows.chmod(0o755)
    if effective["signed"]:
        evidence_target.write_bytes(effective["evidence_bytes"])
    elif evidence_target.exists():
        raise ValueError("stale signing evidence in assembled resources")
    return effective


def signed_summary(effective):
    """Compact binding details for acceptance evidence; None stays unsigned."""
    if not effective.get("signed"):
        return None
    return {"original_sha256": effective["evidence"]["files"][0]["original_sha256"],
            "signed_sha256": effective["binary_sha256"],
            "evidence_sha256": _sha256(effective["evidence_bytes"]),
            "central_workflow_ref": CENTRAL_WORKFLOW}


__all__ = ["stage", "stage_command", "accepted", "stage_windows_assembly", "signed_summary",
           "SIGNED_SUFFIX", "EVIDENCE_SUFFIX"]

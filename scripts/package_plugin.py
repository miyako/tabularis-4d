#!/usr/bin/env python3
"""Package the Tabularis driver plugin from the verified native CLI builds.

    python3 scripts/package_plugin.py --root . [--out dist]

Reads build/<target>/tabularis-4d[.exe] and its build-manifest.json (the same
same-source native builds the component is assembled from) and writes, per
Tabularis registry platform, a flat ZIP holding `.tabularium`, the executable
(mode 0755), LICENSE and the Go runtime notice:

    tabularis-4d-plugin-darwin-arm64.zip   (macos-arm64)
    tabularis-4d-plugin-darwin-x64.zip     (macos-x64)
    tabularis-4d-plugin-win-x64.zip        (windows-x64)

plus `default.tabularium` (the standalone manifest the Tabularis registry reads
from release assets) and `tabularis-4d-plugin.json`, the evidence binding each
ZIP to its native build. `verify()` re-checks that evidence before publication.

For an Apple-signed release (dist/<repository>-signing.json present), the macOS
ZIPs carry the matching architecture slice of the Developer ID-signed,
notarized universal CLI taken from the final component ZIP instead of the
unsigned thin build. A slice is the exact bytes `lipo -thin` produces, keeps its
own embedded signature, and its code hash is covered by the component's
notarization; packaging requires `codesign --verify --strict` to pass on it.
The evidence's `macos_signing` binding lets `verify()` re-extract each slice
from the accepted component ZIP without macOS tools.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import platform as host_platform
import re
import struct
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_provenance import commit, verify as verify_build  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = (("darwin-arm64", "macos-arm64"), ("darwin-x64", "macos-x64"), ("win-x64", "windows-x64"))
MANIFEST = "plugin/.tabularium"
STANDALONE = "default.tabularium"
EPOCH = (1980, 1, 1, 0, 0, 0)
MACOS_CPU_TYPES = {"macos-x64": 0x01000007, "macos-arm64": 0x0100000C}
MACOS_SIGNING_KEYS = {"component_zip_sha256", "universal_sha256", "signing_proof_sha256", "slices"}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def _settings(root):
    root = Path(root)
    manifest_bytes = (root / MANIFEST).read_bytes()
    manifest = json.loads(manifest_bytes)
    package = json.loads((root / "package.json").read_text(encoding="utf-8"))
    template = json.loads((root / "template.json").read_text(encoding="utf-8"))
    cli = template.get("cli")
    if manifest.get("version") != package.get("version"):
        raise ValueError(f"{MANIFEST} version {manifest.get('version')!r} differs from package.json "
                         f"version {package.get('version')!r}")
    if manifest.get("executable") != cli:
        raise ValueError(f"{MANIFEST} executable {manifest.get('executable')!r} must be the CLI name {cli!r}")
    if manifest.get("kind", "driver") != "driver":
        raise ValueError(f"{MANIFEST} kind must be driver")
    return manifest_bytes, manifest, cli


def fat_slices(data):
    """Return {target: slice bytes} for the macOS targets of a universal Mach-O."""
    if len(data) < 8:
        raise ValueError("universal macOS CLI is truncated")
    magic, count = struct.unpack_from(">II", data, 0)
    if magic not in (0xCAFEBABE, 0xCAFEBABF) or not 0 < count <= 8:
        raise ValueError("macOS CLI is not a universal Mach-O")
    wide = magic == 0xCAFEBABF
    entry, layout = (32, ">iiQQII") if wide else (20, ">iiIII")
    if len(data) < 8 + entry * count:
        raise ValueError("universal macOS CLI header is truncated")
    slices = {}
    for index in range(count):
        cputype, _, offset, size = struct.unpack_from(layout, data, 8 + entry * index)[:4]
        for target, expected in MACOS_CPU_TYPES.items():
            if cputype == expected:
                if target in slices or size <= 0 or offset + size > len(data):
                    raise ValueError("universal macOS CLI has an invalid " + target + " slice")
                slices[target] = data[offset:offset + size]
    if set(slices) != set(MACOS_CPU_TYPES):
        raise ValueError("universal macOS CLI must contain exactly the x86_64 and arm64 slices")
    return slices


def _component_cli(zip_path, repository, cli):
    with zipfile.ZipFile(zip_path) as archive:
        return archive.read(f"{repository}.4dbase/Contents/Resources/bin/macOS/{cli}")


def codesign_verify(data, target):
    """Fail closed unless macOS codesign accepts the signed slice."""
    if host_platform.system() != "Darwin":
        raise ValueError("signed macOS plugin packaging requires macOS codesign")
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / target
        path.write_bytes(data)
        result = subprocess.run(["codesign", "--verify", "--strict", str(path)],
                                capture_output=True, text=True)
    if result.returncode != 0:
        raise ValueError(f"signed {target} slice failed codesign verification: {result.stderr.strip()}")


def _signed_macos(root, repository, cli, verify_signature):
    """Slices of the signed universal CLI in the final component ZIP, or None."""
    proof = root / "dist" / f"{repository}-signing.json"
    if not proof.exists():
        return None
    component = root / "dist" / f"{repository}.zip"
    if proof.is_symlink() or not component.is_file() or component.is_symlink():
        raise ValueError("Apple-signed packaging requires the final component ZIP beside its signing proof")
    universal = _component_cli(component, repository, cli)
    slices = fat_slices(universal)
    for target, data in slices.items():
        verify_signature(data, target)
    return slices, {
        "component_zip_sha256": sha256(component.read_bytes()),
        "universal_sha256": sha256(universal),
        "signing_proof_sha256": sha256(proof.read_bytes()),
    }


def _names(cli):
    return {platform: f"{cli}-plugin-{platform}.zip" for platform, _ in PLATFORMS}


def _entry(name, data, mode):
    info = zipfile.ZipInfo(name, EPOCH)
    info.create_system = 3  # Unix, so Tabularis applies the mode on extraction
    info.external_attr = (0o100000 | mode) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    return info, data


def build_zip(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for info, data in sorted(entries, key=lambda item: item[0].filename):
            archive.writestr(info, data)
    return buffer.getvalue()


def package(root=ROOT, out=None, verify_signature=codesign_verify):
    root = Path(root).resolve()
    out = Path(out) if out else root / "dist"
    manifest_bytes, manifest, cli = _settings(root)
    repository = json.loads((root / "template.json").read_text(encoding="utf-8"))["repository"]
    signed_macos = _signed_macos(root, repository, cli, verify_signature)
    macos_slices = []
    license_bytes = (root / "LICENSE").read_bytes()
    go_license = (root / "cli/licenses/Go-LICENSE.txt").read_bytes()
    names = _names(cli)
    out.mkdir(parents=True, exist_ok=True)
    assets = []
    windows_signing_summary = None
    for platform, target in PLATFORMS:
        executable = cli + (".exe" if target.startswith("windows") else "")
        binary = root / "build" / target / executable
        if not binary.is_file() or binary.is_symlink():
            raise ValueError(f"missing native build {binary.relative_to(root)}; build or download all three targets")
        build = verify_build(root, target, binary)
        effective = binary
        binary_sha256 = build["binary_sha256"]
        if target == "windows-x64":
            # The plugin ZIP ships the centrally Authenticode-signed Windows
            # executable when a complete verified staged pair exists; the
            # unsigned build manifest stays the provenance record.
            import windows_signing
            signed = windows_signing.accepted(root, cli)
            effective = signed["binary"]
            binary_sha256 = signed["binary_sha256"]
            if signed["signed"]:
                windows_signing_summary = windows_signing.signed_summary(signed)
        payload = effective.read_bytes()
        if signed_macos is not None and target in MACOS_CPU_TYPES:
            payload = signed_macos[0][target]
            binary_sha256 = sha256(payload)
            macos_slices.append({"target": target, "original_sha256": build["binary_sha256"],
                                 "signed_sha256": binary_sha256})
        data = build_zip([
            _entry(".tabularium", manifest_bytes, 0o644),
            _entry(executable, payload, 0o755),
            _entry("LICENSE", license_bytes, 0o644),
            _entry("licenses/Go-LICENSE.txt", go_license, 0o644),
        ])
        path = out / names[platform]
        path.write_bytes(data)
        assets.append({"path": path.name, "platform": platform, "target": target, "bytes": len(data),
                       "sha256": sha256(data), "binary_sha256": binary_sha256})
    (out / STANDALONE).write_bytes(manifest_bytes)
    evidence = {"schema": 1, "id": manifest.get("id"), "version": manifest["version"], "commit": commit(root),
                "manifest_sha256": sha256(manifest_bytes), "assets": assets}
    if windows_signing_summary is not None:
        evidence["windows_signing"] = windows_signing_summary
    if signed_macos is not None:
        evidence["macos_signing"] = {**signed_macos[1], "slices": macos_slices}
    (out / f"{cli}-plugin.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return evidence


def _verify_macos_signing(evidence, out, repository, cli, binaries):
    """Return {target: signed slice SHA-256} re-extracted from the accepted component ZIP."""
    summary = evidence.get("macos_signing")
    if not isinstance(summary, dict) or set(summary) != MACOS_SIGNING_KEYS:
        raise ValueError("Apple-signed release requires the Tabularis plugin macos_signing binding")
    component, proof = out / f"{repository}.zip", out / f"{repository}-signing.json"
    for path in (component, proof):
        if not path.is_file() or path.is_symlink():
            raise ValueError("macOS plugin signing binding needs " + path.name)
    universal = _component_cli(component, repository, cli)
    if (summary["component_zip_sha256"] != sha256(component.read_bytes())
            or summary["universal_sha256"] != sha256(universal)
            or summary["signing_proof_sha256"] != sha256(proof.read_bytes())):
        raise ValueError("macOS plugin signing binding does not match the accepted component")
    slices = fat_slices(universal)
    entries = summary["slices"]
    if (not isinstance(entries, list) or [item.get("target") if isinstance(item, dict) else None
                                          for item in entries] != ["macos-arm64", "macos-x64"]):
        raise ValueError("macOS plugin signing binding must list macos-arm64 and macos-x64")
    signed = {}
    for item in entries:
        target = item["target"]
        if (set(item) != {"target", "original_sha256", "signed_sha256"}
                or item["original_sha256"] != binaries.get(target)
                or item["signed_sha256"] != sha256(slices[target])
                or item["signed_sha256"] == item["original_sha256"]):
            raise ValueError("macOS plugin signing binding is not a verified slice: " + target)
        signed[target] = item["signed_sha256"]
    return signed


def verify(root, out, revision, binaries, apple_signing=False):
    """Check packaged plugin assets in `out` against the evidence and accepted builds.

    `binaries` maps each native target to the binary SHA-256 accepted for the
    release. With `apple_signing`, the macOS ZIPs must carry the signed slices of
    the accepted component's universal CLI. Returns the asset paths to publish.
    """
    root, out = Path(root).resolve(), Path(out)
    manifest_bytes, manifest, cli = _settings(root)
    evidence_path = out / f"{cli}-plugin.json"
    if not evidence_path.is_file() or evidence_path.is_symlink():
        raise ValueError("Tabularis plugin evidence is missing: " + evidence_path.name)
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    if (evidence.get("schema") != 1 or evidence.get("version") != manifest["version"]
            or evidence.get("commit") != revision or evidence.get("manifest_sha256") != sha256(manifest_bytes)):
        raise ValueError("Tabularis plugin evidence does not match the release source")
    repository = json.loads((root / "template.json").read_text(encoding="utf-8"))["repository"]
    if apple_signing:
        signed_macos = _verify_macos_signing(evidence, out, repository, cli, binaries)
    elif "macos_signing" in evidence:
        raise ValueError("unsigned release must not carry a macOS plugin signing binding")
    else:
        signed_macos = {}
    names = _names(cli)
    assets = evidence.get("assets")
    if not isinstance(assets, list) or [a.get("platform") for a in assets] != [p for p, _ in PLATFORMS]:
        raise ValueError("Tabularis plugin evidence must list darwin-arm64, darwin-x64 and win-x64")
    paths = []
    for asset, (platform, target) in zip(assets, PLATFORMS):
        path = out / names[platform]
        if asset.get("path") != path.name or asset.get("target") != target:
            raise ValueError("unexpected Tabularis plugin asset: " + str(asset.get("path")))
        if not path.is_file() or path.is_symlink():
            raise ValueError("Tabularis plugin asset is missing: " + path.name)
        data = path.read_bytes()
        if len(data) != asset.get("bytes") or sha256(data) != asset.get("sha256"):
            raise ValueError("Tabularis plugin asset differs from its evidence: " + path.name)
        if target in signed_macos:
            if asset.get("binary_sha256") != signed_macos[target]:
                raise ValueError("Tabularis plugin macOS binary is not the signed slice: " + target)
        elif binaries.get(target) != asset.get("binary_sha256"):
            # Only the Windows asset may bind a centrally signed executable;
            # the summary must then re-bind the unsigned accepted build.
            summary = evidence.get("windows_signing") if target == "windows-x64" else None
            from verify_signed_windows_artifact import CENTRAL_WORKFLOW
            if not isinstance(summary, dict) or set(summary) != {
                    "original_sha256", "signed_sha256", "evidence_sha256",
                    "central_workflow_ref"}:
                raise ValueError("Tabularis plugin binary was not the accepted native build: " + target)
            if (summary["signed_sha256"] != asset.get("binary_sha256")
                    or summary["original_sha256"] != binaries.get(target)
                    or summary["original_sha256"] == summary["signed_sha256"]
                    or not re.fullmatch(r"[0-9a-f]{64}", str(summary["evidence_sha256"]))
                    or summary["central_workflow_ref"] != CENTRAL_WORKFLOW):
                raise ValueError("Tabularis plugin Windows signing summary is not a verified binding")
        executable = cli + (".exe" if target.startswith("windows") else "")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names_in = sorted(archive.namelist())
            if names_in != sorted([".tabularium", executable, "LICENSE", "licenses/Go-LICENSE.txt"]):
                raise ValueError(f"unexpected entries in {path.name}: {names_in}")
            if archive.read(".tabularium") != manifest_bytes:
                raise ValueError("plugin manifest inside " + path.name + " differs from " + MANIFEST)
            if sha256(archive.read(executable)) != asset["binary_sha256"]:
                raise ValueError("executable inside " + path.name + " differs from the accepted build")
            if (archive.getinfo(executable).external_attr >> 16) & 0o777 != 0o755:
                raise ValueError("executable inside " + path.name + " is not mode 0755")
        paths.append(path)
    standalone = out / STANDALONE
    if not standalone.is_file() or standalone.is_symlink() or standalone.read_bytes() != manifest_bytes:
        raise ValueError(STANDALONE + " must equal " + MANIFEST)
    return [*paths, standalone, evidence_path]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, help="output directory (default: ROOT/dist)")
    args = parser.parse_args()
    try:
        evidence = package(args.root, args.out)
    except (OSError, ValueError) as error:
        print("package_plugin: " + str(error), file=sys.stderr)
        return 1
    print(json.dumps(evidence, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

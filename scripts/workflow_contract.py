#!/usr/bin/env python3
"""Validate the inherited CI, Bump version and Build roles without mutations."""
import argparse
import json
from pathlib import Path, PurePosixPath
import re
import shlex


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "miyako/tabularis-4d"
REPOSITORY_ID = "1478512806"
OWNER_ID = "1725068"
CENTRAL_SIGNING_WORKFLOW = (
    "miyako/4d-windows-signing/.github/workflows/sign-windows.yml"
    "@64b109de5473650452815bffe045dc2006abfaf4"
)
CHECKOUT_ACTION_SHA = "11bd71901bbe5b1630ceea73d27597364c9af683"  # actions/checkout v4.2.2
PYTHON_SETUP_ACTION_SHA = "a26af69be951a213d495a4c3e4e4022e16d87065"  # actions/setup-python v5.6.0
GO_SETUP_ACTION_SHA = "d35c59abb061a4a6fb18e82ac0862c26744d6ab5"  # actions/setup-go v5.5.0
UPLOAD_ARTIFACT_ACTION_SHA = "ea165f8d65b6e75b540449e92b4886f43607fa02"  # actions/upload-artifact v4.6.2
DOWNLOAD_ARTIFACT_ACTION_SHA = "d3f86a106a0bac45b974a628896c90dbdf5c8093"  # actions/download-artifact v4.6.0
SECRETS = {
    "APPLE_DEVELOPER_ID_CERTIFICATE", "APPLE_DEVELOPER_ID_CERTIFICATE_PASSWORD",
    "KEYCHAIN_PASSWORD", "NOTARYTOOL_APPLE_ID", "NOTARYTOOL_TEAM_ID",
    "NOTARYTOOL_PASSWORD", "CODESIGN_APPLE_ID",
}
COMMANDS = {
    "workflow_contract.py": "python scripts/workflow_contract.py",
    "generate_icons.py": "python scripts/generate_icons.py",
    "unittest discover": "python -m unittest discover -s tests -v",
    "ci_config.py matrix": "python scripts/ci_config.py matrix",
    "test_cli.py": "python -m unittest discover -s tests -p test_cli.py -v",
    "scripts/build_cli.py": 'python scripts/build_cli.py --target "$CLI_TARGET" --language "$CLI_LANGUAGE"',
    "ci_config.py assemble": "python scripts/ci_config.py assemble",
    "ci_config.py download-tool4d": "python scripts/ci_config.py download-tool4d",
    "release_source.py --repository": 'python scripts/release_source.py --repository "$GITHUB_REPOSITORY" preflight',
    "release_source.py": 'python scripts/release_source.py --repository "$GITHUB_REPOSITORY" bump --mode "$MODE"',
    "sign_release.py": "python scripts/sign_release.py policy --root .",
    "ci_config.py validate": 'python scripts/ci_config.py validate --release --tag "$RELEASE_TAG"',
    "ci_config.py stage-signed-windows": "python scripts/ci_config.py stage-signed-windows --directory build/windows-signed",
    "verify_signed_windows_artifact.py": "python scripts/verify_signed_windows_artifact.py build/windows-signed",
    "pip install -r tooling/requirements-workflow.txt": "python -m pip install -r tooling/requirements-workflow.txt",
    "scripts/release_assets.py": '''
signing=()
if [ "$APPLE_SIGNING" = "true" ]; then signing+=(--require-apple-signing); fi
python scripts/release_assets.py --repository "$GH_REPO" --tag "$RELEASE_TAG" \\
  --sha "$RELEASE_SHA" "${signing[@]}" --create-tag --publish
''',
}
def shell_tokens(text):
    tokens = shlex.split(text.replace("\\\n", ""), comments=True)
    if tokens and tokens[0] == "python3":
        tokens[0] = "python"
    return tokens


def invocation(step, expected, label):
    require(shell_tokens(step["run"]) == shell_tokens(expected),
            "required executable invocation: " + label)


def require(condition, message):
    if not condition:
        raise ValueError("workflow contract: " + message)


def regular(root, relative):
    path = root / relative
    require(path.is_file() and not any(p.is_symlink() for p in (path, *path.parents)),
            "required regular file: " + str(relative))
    return path


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate configuration key: " + str(key))
        result[key] = value
    return result


def configuration(root):
    value = json.loads(regular(root, "workflow-contract.json").read_text(),
                       object_pairs_hook=unique)
    require(isinstance(value, dict) and set(value) == {"schema", "profile", "version_surfaces"},
            "unsupported configuration fields")
    require(type(value["schema"]) is int and value["schema"] == 1
            and value["profile"] == "cli-universal-v1", "unsupported workflow profile")
    require(isinstance(value["version_surfaces"], list), "version_surfaces must be an array")
    identities = set()
    for surface in value["version_surfaces"]:
        require(isinstance(surface, dict), "version surface must be an object")
        kind = surface.get("kind")
        fields = ({"kind", "path", "pointer"} if kind == "json-pointer"
                  else {"kind", "path", "prefix", "suffix", "count"})
        require(kind in {"json-pointer", "literal"} and set(surface) == fields,
                "unsupported version surface")
        path = surface["path"]
        require(isinstance(path, str) and path and "\\" not in path and ":" not in path
                and not PurePosixPath(path).is_absolute()
                and all(part not in {"", ".", ".."} for part in path.split("/"))
                and path.split("/")[0] not in {".git", ".github", "build", "dist", ".tools"}
                and path not in {"workflow-contract.json", "release-policy.json"},
                "unsafe version surface path")
        if kind == "json-pointer":
            pointer = surface["pointer"]
            require(isinstance(pointer, str) and pointer.startswith("/")
                    and not re.search(r"~(?![01])", pointer), "invalid version JSON pointer")
            identity = (path, kind, pointer)
        else:
            require(all(isinstance(surface[field], str) and surface[field]
                        for field in ("prefix", "suffix"))
                    and type(surface["count"]) is int and surface["count"] > 0,
                    "literal surface requires delimiters and a positive exact count")
            identity = (path, kind, surface["prefix"], surface["suffix"])
        require(identity not in identities, "duplicate version surface")
        identities.add(identity)
    return value


def yaml_document(path):
    try:
        import yaml
    except ImportError as error:
        raise ValueError("install tooling/requirements-workflow.txt before workflow validation") from error

    class Loader(yaml.SafeLoader):
        pass

    Loader.yaml_implicit_resolvers = {
        key: [(tag, regex) for tag, regex in entries
              if tag != "tag:yaml.org,2002:bool"]
        for key, entries in Loader.yaml_implicit_resolvers.items()
    }
    Loader.add_implicit_resolver("tag:yaml.org,2002:bool",
                                 re.compile(r"^(?:true|false)$"), list("tf"))

    def mapping(loader, node):
        require(not any(key.value == "<<" for key, _ in node.value),
                "YAML merge keys are not supported")
        return unique([(loader.construct_object(key), loader.construct_object(value))
                       for key, value in node.value])

    Loader.add_constructor("tag:yaml.org,2002:map", mapping)
    try:
        value = yaml.load(path.read_text(encoding="utf-8"), Loader=Loader)
    except yaml.YAMLError as error:
        raise ValueError("invalid workflow YAML: " + str(error)) from error
    require(isinstance(value, dict), "workflow YAML must be an object")
    return value


def validate(root=ROOT):
    root = Path(root).resolve()
    configuration(root)
    folder = root / ".github/workflows"
    require(folder.is_dir() and not folder.is_symlink(), "missing workflow directory")
    require({p.name for p in folder.iterdir()}
            == {"ci.yml", "bump-version.yml", "build.yml", "icons.yml", "windows-signing.yml"},
            "exactly ci.yml, bump-version.yml, build.yml, icons.yml and windows-signing.yml are required")
    documents = {name: yaml_document(regular(root, ".github/workflows/" + name + ".yml"))
                 for name in ("ci", "bump-version", "build", "icons")}
    signing = yaml_document(regular(root, ".github/workflows/windows-signing.yml"))
    ci, bump, build, icons = documents["ci"], documents["bump-version"], documents["build"], documents["icons"]
    require(ci.get("name") == "CI" and bump.get("name") == "Bump version"
            and build.get("name") == "Build" and icons.get("name") == "Icons",
            "workflow names must be CI/Bump version/Build/Icons")
    ci_trigger = ci.get("on")
    require(isinstance(ci_trigger, dict), "CI triggers must be an object")
    reusable = ci_trigger.get("workflow_call")
    require(isinstance(reusable, dict) and set(reusable) == {"inputs"}, "unexpected reusable CI fields")
    calls = reusable["inputs"]
    require(isinstance(calls, dict) and all(isinstance(value, dict) for value in calls.values()),
            "reusable CI inputs must be objects")
    semantic_trigger = dict(ci_trigger, workflow_call={"inputs": {
        name: {key: value for key, value in fields.items() if key != "description"}
        for name, fields in calls.items()}})
    require(semantic_trigger == {
        "push": {"branches": ["**"]}, "pull_request": None, "workflow_dispatch": None,
        "workflow_call": {"inputs": {
            "source_sha": {"type": "string", "default": ""},
            "release_call": {"type": "boolean", "default": False}}},
    }, "CI triggers/reusable inputs must retain the canonical contract")
    require(icons.get("on") == {"push": {"paths": ["assets/logo.png"]}},
            "Icons must trigger only on assets/logo.png changes")
    require(icons.get("concurrency") == {
        "group": "icons-${{ github.ref }}", "cancel-in-progress": False},
        "serialize icon regeneration per selected branch")
    for document in (bump, build):
        trigger = document.get("on")
        require(isinstance(trigger, dict) and set(trigger) == {"workflow_dispatch"},
                "release-facing actions must be manual only")
    bump_inputs = bump["on"]["workflow_dispatch"]["inputs"]
    require(set(bump_inputs) == {"mode"}, "Bump version accepts only mode")
    mode = bump_inputs["mode"]
    require(mode.get("type") == "choice" and mode.get("required") is True
            and mode.get("options") == ["patch", "minor", "major"] and mode.get("default") == "patch",
            "Bump version requires patch/minor/major with default patch")
    dispatch = build["on"]["workflow_dispatch"]
    require(not (dispatch or {}).get("inputs"), "Build has no inputs: signing follows the version policy")
    require(build.get("concurrency") == {"group": "publish", "cancel-in-progress": False},
            "Build must not cancel an active publication")
    require(bump.get("concurrency") == {
        "group": "bump-version-${{ github.ref }}", "cancel-in-progress": False},
        "serialize source bumps per selected branch")
    expected_jobs = {
        "ci": {"configuration": None, "native": "configuration", "assembly": ["configuration", "native"]},
        "bump-version": {"bump": None},
        "build": {"preflight": None, "native": "preflight", "stage-windows": "native",
                  "sign-windows": "stage-windows", "compile": ["preflight", "native", "stage-windows", "sign-windows"],
                  "publish": ["preflight", "compile"]},
        "icons": {"regenerate": None},
    }
    for name, document in documents.items():
        require(document.get("permissions") == {"contents": "read"}, "default contents permission must be read")
        jobs = document["jobs"]
        # GitHub rejects entire workflow files whose job identifiers start with
        # a digit: the run is created, fails, and carries zero jobs/check runs
        # while being labeled by the file path instead of the workflow name.
        # Observed live with a job id "4d-acceptance" (miyako/webp run
        # 44876802506); the renamed identical file parsed and ran (44876936674).
        for job_name in jobs:
            require(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", job_name),
                    "job identifiers must start with a letter or underscore "
                    "(the workflow file is invalid otherwise): " + name + ":" + job_name)
        require(set(jobs) == set(expected_jobs[name]), "unsupported job graph: " + name)
        for job_name, job in jobs.items():
            require(job.get("needs") == expected_jobs[name][job_name], "missing mandatory job dependency")
            permissions = ({"contents": "write"} if (name, job_name) in {
                ("bump-version", "bump"), ("build", "publish"), ("icons", "regenerate")}
                else {"contents": "read", "actions": "read", "id-token": "write"}
                if (name, job_name) == ("build", "sign-windows")
                else {"contents": "read", "actions": "read"}
                if (name, job_name) == ("build", "compile") else None)
            require(job.get("permissions") == permissions, "unexpected job write permission")
            require(name == "ci" or "if" not in job, "release jobs cannot bypass acceptance")
            require("continue-on-error" not in job, "job failure bypass prohibited")
            for step in job.get("steps", []):
                require("continue-on-error" not in step, "step failure bypass prohibited")
                if step.get("uses") == "actions/checkout@v4":
                    expected_ref = ("${{ inputs.source_sha || github.sha }}" if name == "ci" else
                                    "${{ github.sha }}" if job_name in {"bump", "preflight", "regenerate"}
                                    else "${{ needs.preflight.outputs.source_sha }}")
                    require(step.get("with", {}).get("ref") == expected_ref, "checkout must use canonical source SHA")
                    if job_name in {"bump", "preflight", "publish", "regenerate"}:
                        require(step["with"].get("fetch-depth") == 0, "release source requires full history")
    native = build["jobs"]["native"]
    require(native.get("uses") == "./.github/workflows/ci.yml"
            and native.get("with") == {"source_sha": "${{ needs.preflight.outputs.source_sha }}", "release_call": True},
            "Build must reuse CI at the dispatch SHA without duplicate host acceptance")

    # Central Authenticode signing of the Windows CLI (fail-closed on Build).
    template = json.loads((root / "template.json").read_text(encoding="utf-8"))
    cli, language = template.get("cli", ""), template.get("language", "")

    def normalized(value):
        return re.sub(r"\s+", " ", value or "").strip()

    stage_job, sign_job = build["jobs"]["stage-windows"], build["jobs"]["sign-windows"]
    require(sign_job.get("uses") == CENTRAL_SIGNING_WORKFLOW
            and sign_job.get("with") == {
                "unsigned-artifact-id": "${{ needs.stage-windows.outputs.artifact-id }}",
                "unsigned-artifact-digest": "${{ needs.stage-windows.outputs.artifact-digest }}"},
            "Build must sign the staged Windows executable through the pinned central service")
    require(len(stage_job["steps"]) == 2,
            "stage-windows must only re-upload the built Windows executable")
    require(stage_job["steps"][0].get("uses") == "actions/download-artifact@v4"
            and stage_job["steps"][0]["with"] == {"name": "cli-windows-x64", "path": "build/windows-x64"},
            "stage-windows must download the exact native Windows artifact")
    stage_upload = stage_job["steps"][1]
    require(stage_upload.get("id") == "unsigned"
            and stage_upload.get("uses") == "actions/upload-artifact@" + UPLOAD_ARTIFACT_ACTION_SHA
            and stage_upload["with"] == {
                "name": "windows-unsigned-${{ github.run_id }}-${{ github.run_attempt }}",
                "path": "build/windows-x64/" + cli + ".exe",
                "if-no-files-found": "error", "retention-days": 1, "compression-level": 0},
            "stage-windows must upload the exact unsigned executable without credentials")
    require(stage_job.get("outputs") == {
        "artifact-id": "${{ steps.unsigned.outputs.artifact-id }}",
        "artifact-digest": "${{ steps.unsigned.outputs.artifact-digest }}"},
        "stage-windows outputs must bind the uploaded artifact identity")

    def command(job, needle, condition=None):
        steps = job["steps"]
        matches = [(index, step) for index, step in enumerate(steps) if needle in step.get("run", "")]
        require(len(matches) == 1, "required unique entry point: " + needle)
        require(matches[0][1].get("if") == condition, "required step cannot be skipped: " + needle)
        if needle in COMMANDS:
            invocation(matches[0][1], COMMANDS[needle], needle)
        return matches[0]

    version = build["jobs"]["preflight"]
    guard = version["steps"][0]
    guard_commands = [tokens for line in guard.get("run", "").splitlines()
                      if (tokens := shell_tokens(line))]
    require(guard.get("if") == "github.ref != 'refs/heads/main'"
            and len(guard_commands) == 2 and guard_commands[0][0] == "echo"
            and guard_commands[1] == ["exit", "1"], "Build requires a fail-closed main guard")
    order = [command(version, needle)[0] for needle in (
        "scripts/workflow_contract.py", "release_source.py --repository",
        "ci_config.py validate", "sign_release.py")]
    require(order == sorted(order), "release preparation order changed")
    require(version["outputs"] == {
        "source_sha": "${{ steps.source.outputs.source_sha }}", "release_tag": "${{ steps.source.outputs.release_tag }}",
        "apple_signing": "${{ steps.signing_policy.outputs.apple_signing }}"},
        "preflight outputs must identify the dispatch SHA/source version/policy")
    source = command(version, "release_source.py --repository")[1]
    require(source.get("id") == "source" and source.get("env") == {"GH_TOKEN": "${{ github.token }}"},
            "preflight must check authenticated remote availability")
    bump_job = bump["jobs"]["bump"]
    require(command(bump_job, "scripts/workflow_contract.py")[0]
            < command(bump_job, "release_source.py")[0], "validate before source mutation")
    require(command(bump_job, "release_source.py")[1].get("env") == {"MODE": "${{ inputs.mode }}"},
            "source-only bump consumes the semantic selector")
    require(command(version, "ci_config.py validate")[1].get("env") == {
        "FOURD_ENABLED": "${{ vars.FOURD_ENABLED }}", "RELEASE_TAG": "${{ steps.source.outputs.release_tag }}"},
        "preflight requires explicit hosted 4D opt-in for the source version")
    for job, allowed in ((bump_job, {"workflow_contract.py", "release_source.py",
                                    "pip install -r tooling/requirements-workflow.txt"}),
                         (version, {"workflow_contract.py", "release_source.py --repository",
                                    "ci_config.py validate", "sign_release.py",
                                    "pip install -r tooling/requirements-workflow.txt"})):
        for step in job["steps"]:
            if step is guard:
                continue
            if "run" in step:
                require(sum(needle in step["run"] for needle in allowed) == 1,
                        "source preparation cannot build, tag, release or dispatch")
            else:
                require(step.get("uses") in {"actions/checkout@v4", "actions/setup-python@v5"},
                        "source preparation may only use checkout and Python setup")
        require(sum(step.get("uses") == "actions/checkout@v4" for step in job["steps"]) == 1,
                "source preparation requires exactly one immutable checkout")
    compile_job = build["jobs"]["compile"]
    require(compile_job["env"].get("RELEASE_SHA") == "${{ needs.preflight.outputs.source_sha }}"
            and compile_job["env"].get("RELEASE_TAG") == "${{ needs.preflight.outputs.release_tag }}",
            "compiler/signing environment must use the version SHA/tag")
    command(compile_job, "ci_config.py validate")
    command(compile_job, "ci_config.py download-tool4d")
    acceptance = [step for step in compile_job["steps"] if "scripts/accept_hosted.py" in step.get("run", "")]
    require(len(acceptance) == 2, "require separate unsigned/signed acceptance branches")
    for step, enabled in zip(acceptance, ("false", "true")):
        require(step.get("if") == "needs.preflight.outputs.apple_signing == '" + enabled + "'",
                "acceptance must follow effective signing policy")
        require(("--require-apple-signing" in step["run"]) == (enabled == "true"),
                "signing cannot be downgraded")
        expected = ('python scripts/accept_hosted.py --repository "$GITHUB_REPOSITORY" '
                    '--tool4d .tools/tool4d.app/Contents/MacOS/tool4d --tag "$RELEASE_TAG"'
                    + (" --require-apple-signing" if enabled == "true" else ""))
        invocation(step, expected, "final package acceptance")
        require(step.get("env", {}) == ({key: "${{ secrets." + key + " }}" for key in SECRETS}
                                       if enabled == "true" else {}), "signing secret contract changed")
    signed_download = [step for step in compile_job["steps"]
                       if (step.get("uses") or "").startswith("actions/download-artifact@")
                       and (step.get("with") or {}).get("artifact-ids")]
    require(len(signed_download) == 1 and signed_download[0]["with"] == {
                "artifact-ids": "${{ needs.sign-windows.outputs.signed-artifact-id }}",
                "path": "build/windows-signed", "merge-multiple": True},
            "compile must download the exact centrally signed artifact by ID")
    require(signed_download[0].get("uses") == "actions/download-artifact@" + DOWNLOAD_ARTIFACT_ACTION_SHA,
            "the signed artifact download must use the pinned download action")
    verify_step = command(compile_job, "verify_signed_windows_artifact.py")[1]
    require(verify_step.get("env") == {
                "GH_TOKEN": "${{ github.token }}",
                "SIGNED_ARTIFACT_ID": "${{ needs.sign-windows.outputs.signed-artifact-id }}",
                "SIGNED_ARTIFACT_DIGEST": "${{ needs.sign-windows.outputs.signed-artifact-digest }}",
                "UNSIGNED_ARTIFACT_ID": "${{ needs.stage-windows.outputs.artifact-id }}",
                "UNSIGNED_ARTIFACT_DIGEST": "${{ needs.stage-windows.outputs.artifact-digest }}"},
            "central signing verification requires the workflow token and exact artifact bindings")
    command(compile_job, "ci_config.py stage-signed-windows")
    signed_order = [command(compile_job, needle)[0] for needle in (
        "verify_signed_windows_artifact.py", "ci_config.py stage-signed-windows", "ci_config.py download-tool4d")]
    require(signed_order == sorted(signed_order), "verified signing must be staged before acceptance")
    for name, document in documents.items():
        references = re.findall(r"secrets\.([A-Z_]+)", json.dumps(document))
        require(sorted(references) == (sorted(SECRETS) if name == "build" else []),
                "secret references outside the signed acceptance step")
        for job in document["jobs"].values():
            for step in job.get("steps", []):
                text = json.dumps(step)
                require("set-release-secrets.sh" not in text and "gh secret set" not in text,
                        "credential setup is user-owned")
                if step is not acceptance[1]:
                    require("secrets." not in text, "secrets must only reach the gated signing stage")
    publication = command(build["jobs"]["publish"], "scripts/release_assets.py")[1]
    require("--create-tag --publish" in publication["run"]
            and '"$RELEASE_SHA"' in publication["run"], "verify accepted assets before atomic tag/publication")
    require(publication["env"].get("RELEASE_SHA") == "${{ needs.preflight.outputs.source_sha }}"
            and publication["env"].get("RELEASE_TAG") == "${{ needs.preflight.outputs.release_tag }}"
            and publication["env"].get("APPLE_SIGNING") == "${{ needs.preflight.outputs.apple_signing }}",
            "publication environment must use the accepted SHA/tag/policy")
    # Nonpublishing Windows signing canary: same caller identity, same central pin.
    signing_jobs = signing.get("jobs", {})
    guard = ("github.repository == '" + REPOSITORY + "' && github.repository_id == '" + REPOSITORY_ID
             + "' && github.repository_owner_id == '" + OWNER_ID + "' && github.ref == 'refs/heads/main'")
    require(signing.get("name") == "Windows signing", "the canary workflow name is fixed")
    require(signing.get("on") == {"workflow_dispatch": None}, "the canary is manual dispatch only")
    require(signing.get("permissions") == {}, "the canary workflow must default to no permissions")
    require(signing.get("concurrency") == {"group": "windows-signing-${{ github.ref }}",
                                           "cancel-in-progress": False},
            "the canary must serialize per branch without cancellation")
    require(set(signing_jobs) == {"build", "sign", "verify"}
            and signing_jobs["sign"].get("needs") == "build"
            and signing_jobs["verify"].get("needs") == ["build", "sign"],
            "unsupported canary job graph")
    for job_name in ("build", "sign"):
        require(normalized(signing_jobs[job_name].get("if")) == guard,
                "canary build/sign jobs require the exact main identity guard")
    canary_build = signing_jobs["build"]
    require(canary_build.get("runs-on") == "windows-2022"
            and canary_build.get("permissions") == {"contents": "read"},
            "the canary builds unsigned on Windows with read-only contents")
    canary_steps = canary_build["steps"]
    require(len(canary_steps) == 5, "unsupported canary build steps")
    require(canary_steps[0].get("uses") == "actions/checkout@" + CHECKOUT_ACTION_SHA
            and canary_steps[0]["with"] == {"persist-credentials": False},
            "canary checkout must be pinned and credential-free")
    require(canary_steps[1].get("uses") == "actions/setup-python@" + PYTHON_SETUP_ACTION_SHA
            and canary_steps[1]["with"] == {"python-version": "3.12"},
            "the canary must use the pinned Python setup")
    require(canary_steps[2].get("uses") == "actions/setup-go@" + GO_SETUP_ACTION_SHA
            and canary_steps[2]["with"] == {"go-version": "1.26.10", "cache": False},
            "the canary must use the pinned Go toolchain")
    build_step = canary_steps[3]
    require(build_step.get("env") == {"TEST_CLI_LANGUAGE": language, "CLI_TARGET": "windows-x64",
                                      "CLI_LANGUAGE": language}
            and build_step.get("shell") == "bash"
            and shell_tokens(build_step["run"]) == shell_tokens(
                'python scripts/build_cli.py --target "$CLI_TARGET" --language "$CLI_LANGUAGE"'),
            "the canary must build and test the exact unsigned native CLI")
    canary_upload = canary_steps[4]
    require(canary_upload.get("id") == "unsigned"
            and canary_upload.get("uses") == "actions/upload-artifact@" + UPLOAD_ARTIFACT_ACTION_SHA
            and canary_upload["with"] == {
                "name": "windows-unsigned-${{ github.run_id }}-${{ github.run_attempt }}",
                "path": "build/windows-x64/" + cli + ".exe",
                "if-no-files-found": "error", "retention-days": 1, "compression-level": 0},
            "the canary uploads the exact unsigned executable")
    require(canary_build.get("outputs") == {
        "artifact-id": "${{ steps.unsigned.outputs.artifact-id }}",
        "artifact-digest": "${{ steps.unsigned.outputs.artifact-digest }}"},
        "canary build outputs must bind the uploaded artifact identity")
    canary_sign = signing_jobs["sign"]
    require(canary_sign.get("uses") == CENTRAL_SIGNING_WORKFLOW
            and canary_sign.get("with") == {
                "unsigned-artifact-id": "${{ needs.build.outputs.artifact-id }}",
                "unsigned-artifact-digest": "${{ needs.build.outputs.artifact-digest }}"}
            and canary_sign.get("permissions") == {"contents": "read", "actions": "read", "id-token": "write"},
            "the canary signs through the pinned central service with OIDC only")
    canary_verify = signing_jobs["verify"]
    require(canary_verify.get("runs-on") == "ubuntu-24.04"
            and canary_verify.get("permissions") == {"actions": "read", "contents": "read"},
            "canary verification runs read-only on Linux")
    require(canary_verify.get("env") == {
        "SIGNED_ARTIFACT_ID": "${{ needs.sign.outputs.signed-artifact-id }}",
        "SIGNED_ARTIFACT_DIGEST": "${{ needs.sign.outputs.signed-artifact-digest }}",
        "UNSIGNED_ARTIFACT_ID": "${{ needs.build.outputs.artifact-id }}",
        "UNSIGNED_ARTIFACT_DIGEST": "${{ needs.build.outputs.artifact-digest }}"},
        "canary verification must bind both artifact identities")
    verify_steps = canary_verify["steps"]
    require(len(verify_steps) == 3
            and verify_steps[0].get("uses") == "actions/checkout@" + CHECKOUT_ACTION_SHA
            and verify_steps[0]["with"] == {"persist-credentials": False},
            "canary verification must check out pinned and credential-free")
    require(verify_steps[1].get("uses") == "actions/download-artifact@" + DOWNLOAD_ARTIFACT_ACTION_SHA
            and verify_steps[1]["with"] == {
                "artifact-ids": "${{ needs.sign.outputs.signed-artifact-id }}",
                "path": "build/windows-signed", "merge-multiple": True},
            "canary verification must download the exact signed artifact")
    require(verify_steps[2].get("env") == {"GH_TOKEN": "${{ github.token }}"}
            and verify_steps[2].get("shell") == "bash"
            and shell_tokens(verify_steps[2]["run"]) == shell_tokens(
                "python3 scripts/verify_signed_windows_artifact.py build/windows-signed"),
            "canary verification must run the pinned verifier helper")
    for needle in ("workflow_contract.py", "unittest discover", "ci_config.py matrix"):
        command(ci["jobs"]["configuration"], needle)
    icons_job = icons["jobs"]["regenerate"]
    command(icons_job, "generate_icons.py")
    command(icons_job, "git push")
    for step in icons_job["steps"]:
        run = step.get("run", "")
        require(not re.search(r"build_cli|accept_hosted|release_assets|sign_release|"
                              r"\bgh\s+release\b|\bgh\s+workflow\b|\bgit\s+tag\b", run),
                "Icons may only regenerate and commit the icon copies")
    native_job = ci["jobs"]["native"]
    require(native_job.get("runs-on") == "${{ matrix.runner }}"
            and native_job.get("strategy") == {
                "fail-fast": False, "matrix": "${{ fromJSON(needs.configuration.outputs.matrix) }}"},
            "native jobs must consume the configured target matrix")
    command(native_job, "test_cli.py")
    command(native_job, "scripts/build_cli.py")
    command(ci["jobs"]["assembly"], "ci_config.py assemble")
    for job in (native_job, ci["jobs"]["assembly"]):
        require(job.get("if") == "needs.configuration.outputs.initialized == 'true'",
                "native/assembly jobs must require initialization")
    for name, jobs in documents.items():
        for job_name, job in jobs["jobs"].items():
            if not (name == "ci" and job_name == "native") and "uses" not in job:
                expected_runner = "macos-15" if job_name in {"assembly", "compile"} else "ubuntu-24.04"
                require(job.get("runs-on") == expected_runner, "unsupported runner for the canonical profile")
            for step in job.get("steps", []):
                if step.get("uses") == "actions/download-artifact@v4":
                    require("if" not in step, "mandatory artifact download cannot be skipped")
                run = step.get("run", "")
                require(not re.search(r"\bgh\s+release\s+(?:create|edit|upload)\b|\bgit\s+tag\b", run),
                        "release mutations belong only in the validated publication helper")
    optional = "vars.FOURD_ENABLED == 'true' && github.ref_type != 'tag' && !inputs.release_call"
    host = command(ci["jobs"]["assembly"], "scripts/accept_hosted.py", optional)[1]
    require(host.get("if") == optional, "CI host acceptance must remain opt-in and nonduplicated")
    invocation(host, 'python scripts/accept_hosted.py --repository "$GITHUB_REPOSITORY" '
                     '--tool4d .tools/tool4d.app/Contents/MacOS/tool4d', "CI package acceptance")
    for name, job, artifacts in (
        ("ci", ci["jobs"]["assembly"], {"component-resources", "compiled-component", "component-acceptance-diagnostics"}),
        ("build", compile_job, {"compiled-release", "release-acceptance-diagnostics"}),
    ):
        uploads = {step["with"]["name"]: step for step in job["steps"]
                   if step.get("uses") == "actions/upload-artifact@v4"}
        require(set(uploads) == artifacts, "missing canonical acceptance artifacts")
        for artifact, step in uploads.items():
            if artifact.endswith("diagnostics"):
                require(step.get("if", "").startswith("always()"), "diagnostics must survive failure")
            elif artifact != "component-resources":
                require("dist/*.zip" in step["with"]["path"]
                        and "dist/*.acceptance.json" in step["with"]["path"]
                        and step["with"].get("if-no-files-found") == "error",
                        "accepted ZIP and adjacent evidence are required")
    policy = command(version, "sign_release.py")[1]
    require(policy.get("env") is None and policy.get("shell") is None,
            "signing policy comes only from release-policy.json")
    for job in (ci["jobs"]["configuration"], version, bump_job, icons_job):
        install = command(job, "pip install -r tooling/requirements-workflow.txt")[0]
        require(install < command(job, "workflow_contract.py")[0],
                "install pinned parser before contract validation")
    for helper in ("workflow_contract.py", "bump_release.py", "release_source.py", "ci_config.py", "build_cli.py",
                   "accept_hosted.py", "sign_release.py", "release_assets.py", "release_ref.py",
                   "generate_icons.py", "set-release-secrets.sh", "windows_signing.py",
                   "verify_signed_windows_artifact.py"):
        regular(root, "scripts/" + helper)
    if (root / "release-policy.json").exists():
        regular(root, "release-policy.json")
    regular(root, "tooling/requirements-workflow.txt")
    return {"schema": 1, "profile": "cli-universal-v1", "status": "passed"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        print(json.dumps(validate(args.root)))
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(2, f"workflow validation failed: {error}\n")


if __name__ == "__main__":
    main()

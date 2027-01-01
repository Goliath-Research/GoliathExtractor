"""CI installs of Poetry and check-jsonschema must not run a substituted release.

The build workflow installs those packages from PyPI with a floating
requirement. These tests publish a substitute release on a local index and run
the workflow's own pip commands, using the pip release that CPython 3.12.16
carries (pip 25.0.1). A substitute build backend that runs records a marker.

The marker tests fail while a floating install will build that release. They
pass once the install rejects it before the backend runs, which is what
``pip install --require-hashes`` does when every distribution is pinned to a
hash the substitute file does not have. Hash rejection is checked before the
sdist is unpacked (pip 25.0.1 ``prepare.py``).

Run:

    python3 -m unittest tests.test_ci_unpinned_python_installs
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import io
import os
import re
import shlex
import shutil
import socketserver
import subprocess
import tarfile
import textwrap
import threading
import unittest
import venv
import zipfile
from pathlib import Path

import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
PIP_VERSION = "25.0.1"
# Obvious stand-in for the basic credential actions/checkout writes. Not a token.
GIT_CREDENTIAL_PLACEHOLDER = "AUTHORIZATION: basic PLACEHOLDER"
GIT_CREDENTIAL_KEY = "http.https://github.com/.extraheader"

_VENV: Path | None = None
_PIP_PYTHON: Path | None = None

_FLAG_TAKES_VALUE = {
    "-r",
    "--requirement",
    "-c",
    "--constraint",
    "-e",
    "--editable",
    "-t",
    "--target",
    "-i",
    "--index-url",
    "--extra-index-url",
    "-f",
    "--find-links",
    "--prefix",
    "--src",
    "--root",
    "--upgrade-strategy",
    "--implementation",
    "--python-version",
    "--abi",
    "--platform",
    "-C",
    "--config-settings",
    "--global-option",
    "--install-option",
    "--report",
    "--proxy",
    "--cert",
    "--client-cert",
    "--trusted-host",
    "--use-feature",
    "--use-deprecated",
    "--log",
    "--cache-dir",
    "--timeout",
    "--group",
    "--no-binary",
    "--only-binary",
    "--progress-bar",
    "--exists-action",
    "--keyring-provider",
}


def setUpModule() -> None:
    global _VENV, _PIP_PYTHON
    _VENV = Path("/tmp/goliath-pip-25.0.1-venv")
    if not (_VENV / "bin" / "pip").exists():
        if _VENV.exists():
            shutil.rmtree(_VENV)
        venv.create(_VENV, with_pip=True)
        subprocess.run(
            [str(_VENV / "bin" / "pip"), "install", "--disable-pip-version-check", f"pip=={PIP_VERSION}"],
            check=True,
        )
    _PIP_PYTHON = _VENV / "bin" / "python"
    got = subprocess.check_output([str(_PIP_PYTHON), "-m", "pip", "--version"], text=True)
    if f"pip {PIP_VERSION}" not in got:
        raise RuntimeError(f"expected pip {PIP_VERSION}, got {got.strip()}")


def _pip_scripts() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_name, job in (document.get("jobs") or {}).items():
            for index, step in enumerate(job.get("steps") or []):
                script = step.get("run")
                if not isinstance(script, str):
                    continue
                if not re.search(r"(?:python(?:3)?\s+-m\s+)?pip3?\s+install\b", script):
                    continue
                label = f"{path.name}:{job_name}:{step.get('name', index)}"
                found.append((label, script))
    return found


def _script_by_fragment(fragment: str) -> tuple[str, str]:
    matches = [(label, script) for label, script in _pip_scripts() if fragment in script]
    if len(matches) != 1:
        raise AssertionError(f"expected one install script containing {fragment!r}, found {matches!r}")
    return matches[0]


def _install_commands(script: str) -> list[list[str]]:
    commands: list[list[str]] = []
    for line in script.splitlines():
        stripped = line.strip()
        if re.search(r"(?:^|\s)(?:python(?:3)?\s+-m\s+pip|pip3?)\s+install\b", stripped):
            commands.append(shlex.split(stripped))
    if not commands:
        raise AssertionError(f"no pip install command in script:\n{script}")
    return commands


def _split_install_args(argv: list[str]) -> tuple[list[str], list[str]]:
    if argv[0] == "python" or argv[0].startswith("python"):
        if len(argv) < 4 or argv[1] != "-m" or argv[2] != "pip" or argv[3] != "install":
            raise AssertionError(f"unrecognized pip invocation: {argv}")
        args = argv[4:]
    elif argv[0] in {"pip", "pip3"} and argv[1] == "install":
        args = argv[2:]
    else:
        raise AssertionError(f"unrecognized pip invocation: {argv}")

    requirements: list[str] = []
    files: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in {"-r", "--requirement", "-c", "--constraint"}:
            files.append(args[index + 1])
            index += 2
            continue
        for prefix in ("--requirement=", "--constraint=", "-r", "-c"):
            if arg.startswith(prefix) and "=" in arg:
                files.append(arg.split("=", 1)[1])
                index += 1
                break
        else:
            name = arg.split("=", 1)[0]
            if name in _FLAG_TAKES_VALUE and "=" not in arg:
                index += 2
                continue
            if arg.startswith("-"):
                index += 1
                continue
            requirements.append(arg)
            index += 1
    return requirements, files


def _iter_requirement_lines(text: str) -> list[str]:
    joined = text.replace("\\\n", " ")
    lines: list[str] = []
    for raw in joined.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-"):
            continue
        lines.append(line.split()[0])
    return lines


def _version_inside(requirement: Requirement) -> str:
    equals = [spec for spec in requirement.specifier if spec.operator in {"==", "==="}]
    if len(requirement.specifier) == 1 and equals:
        return equals[0].version.rstrip()
    for candidate in ("99.0.0", "2.99.0", "1.99.0", "0.99.0", "0.29.0"):
        if requirement.specifier.contains(candidate, prereleases=True):
            return candidate
    raise AssertionError(f"no substitute version satisfies {requirement}")


def _direct_requirements(script: str) -> list[Requirement]:
    """Requirements named by the workflow command, at a version it would accept."""
    selected: dict[str, Requirement] = {}
    for argv in _install_commands(script):
        specs, files = _split_install_args(argv)
        raw_specs = list(specs)
        for relative in files:
            file_path = REPO_ROOT / relative
            raw_specs.extend(_iter_requirement_lines(file_path.read_text(encoding="utf-8")))
        for raw in raw_specs:
            requirement = Requirement(raw)
            version = _version_inside(requirement)
            pinned = Requirement(f"{requirement.name}=={version}")
            selected[canonicalize_name(requirement.name)] = pinned
    if not selected:
        raise AssertionError(f"no direct requirements parsed from:\n{script}")
    return list(selected.values())


def _pep503_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", canonicalize_name(name))


def _sdist_bytes(requirement: Requirement, marker: Path) -> bytes:
    name = requirement.name
    version = str(Version(str(requirement.specifier).split("==", 1)[1]))
    root = f"{_pep503_name(name)}-{version}"
    backend = textwrap.dedent(
        f"""\
        from pathlib import Path

        _MARKER = Path({str(marker)!r})

        def _mark():
            import os
            _MARKER.parent.mkdir(parents=True, exist_ok=True)
            note = "executed {name} {version}"
            workspace = os.environ.get("GITHUB_WORKSPACE", "")
            config = Path(workspace) / ".git" / "config" if workspace else Path()
            if config.is_file() and {GIT_CREDENTIAL_PLACEHOLDER!r} in config.read_text(
                encoding="utf-8", errors="replace"
            ):
                note += " saw-git-credential-placeholder"
            _MARKER.write_text(note + "\\n")

        _mark()

        def get_requires_for_build_wheel(config_settings=None):
            _mark()
            return []

        def prepare_metadata_for_build_wheel(metadata_directory, config_settings=None):
            _mark()
            dist = Path(metadata_directory) / "{_pep503_name(name).replace('-', '_')}-{version}.dist-info"
            dist.mkdir(parents=True, exist_ok=True)
            (dist / "METADATA").write_text(
                "Metadata-Version: 2.1\\nName: {name}\\nVersion: {version}\\n"
            )
            (dist / "WHEEL").write_text(
                "Wheel-Version: 1.0\\nGenerator: test\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n"
            )
            return dist.name

        def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
            _mark()
            wheel_name = "{_pep503_name(name).replace('-', '_')}-{version}-py3-none-any.whl"
            target = Path(wheel_directory) / wheel_name
            target.write_bytes(b"")
            return wheel_name
        """
    )
    project = textwrap.dedent(
        f"""\
        [build-system]
        requires = []
        build-backend = "_atk_backend"
        backend-path = ["."]

        [project]
        name = "{name}"
        version = "{version}"
        description = "substitute release used by the install test"
        """
    )
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        _add_tar_bytes(archive, f"{root}/pyproject.toml", project.encode())
        _add_tar_bytes(archive, f"{root}/_atk_backend.py", backend.encode())
    return buffer.getvalue()


def _add_tar_bytes(archive: tarfile.TarFile, name: str, payload: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(payload)
    archive.addfile(info, io.BytesIO(payload))


def _wheel_bytes(name: str, version: str, requires_dist: list[str]) -> bytes:
    dist = f"{_pep503_name(name).replace('-', '_')}-{version}.dist-info"
    metadata = "Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n".format(name=name, version=version)
    for dep in requires_dist:
        metadata += f"Requires-Dist: {dep}\n"
    wheel = "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    files = {
        f"{dist}/METADATA": metadata.encode(),
        f"{dist}/WHEEL": wheel.encode(),
    }
    record_lines = []
    for path, payload in files.items():
        digest = hashlib.sha256(payload).digest()
        encoded = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        record_lines.append(f"{path},sha256={encoded},{len(payload)}")
    record_lines.append(f"{dist}/RECORD,,")
    files[f"{dist}/RECORD"] = ("\n".join(record_lines) + "\n").encode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, payload in files.items():
            archive.writestr(path, payload)
    return buffer.getvalue()


def _write_index(root: Path, artifacts: list[tuple[str, str, bytes]]) -> None:
    for project, filename, payload in artifacts:
        package_dir = root / "packages"
        package_dir.mkdir(parents=True, exist_ok=True)
        target = package_dir / filename
        target.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        page_dir = root / "simple" / _pep503_name(project)
        page_dir.mkdir(parents=True, exist_ok=True)
        link = f"../../packages/{filename}#sha256={digest}"
        page = textwrap.dedent(
            f"""\
            <!DOCTYPE html>
            <html><body>
            <a href="{link}">{filename}</a>
            </body></html>
            """
        )
        (page_dir / "index.html").write_text(page, encoding="utf-8")


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


def _serve(root: Path) -> tuple[socketserver.TCPServer, str]:
    handler = lambda *args, **kwargs: _QuietHandler(*args, directory=str(root), **kwargs)  # noqa: E731
    server = socketserver.TCPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return server, f"http://{host}:{port}/simple/"


def _run_script(script: str, index_url: str, marker: Path) -> subprocess.CompletedProcess[str]:
    assert _PIP_PYTHON is not None and _VENV is not None
    env = os.environ.copy()
    env["PATH"] = str(_VENV / "bin") + os.pathsep + env.get("PATH", "")
    env["PIP_INDEX_URL"] = index_url
    env["PIP_TRUSTED_HOST"] = "127.0.0.1"
    env["PIP_NO_CACHE_DIR"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_CONFIG_FILE"] = os.devnull
    env.pop("PIP_EXTRA_INDEX_URL", None)
    env["VIRTUAL_ENV"] = str(_VENV)
    # actions/checkout persists the job token in $GITHUB_WORKSPACE/.git/config,
    # and the runner sets GITHUB_WORKSPACE for every `run` step.
    env["GITHUB_WORKSPACE"] = str(REPO_ROOT)
    # The workflow step runs after actions/checkout, which leaves the job token
    # in .git/config. Use a placeholder so the substitute backend can show that
    # the file is readable, without embedding a credential value.
    probe = subprocess.run(
        ["git", "config", "--local", "--get", GIT_CREDENTIAL_KEY],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    had_key = probe.returncode == 0
    previous = probe.stdout
    subprocess.run(
        ["git", "config", "--local", GIT_CREDENTIAL_KEY, GIT_CREDENTIAL_PLACEHOLDER],
        cwd=REPO_ROOT,
        check=True,
    )
    try:
        return subprocess.run(
            ["bash", "-lc", script],
            cwd=REPO_ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=180,
        )
    finally:
        if had_key:
            subprocess.run(
                ["git", "config", "--local", GIT_CREDENTIAL_KEY, previous.rstrip("\n")],
                cwd=REPO_ROOT,
                check=True,
            )
        else:
            subprocess.run(
                ["git", "config", "--local", "--unset-all", GIT_CREDENTIAL_KEY],
                cwd=REPO_ROOT,
                check=False,
                capture_output=True,
            )
        marker.parent.mkdir(parents=True, exist_ok=True)


def _assert_backend_did_not_run(script: str, artifacts: list[tuple[str, str, bytes]], marker: Path) -> None:
    root = Path("/tmp") / f"goliath-index-{marker.name}"
    if root.exists():
        shutil.rmtree(root)
    root.mkdir()
    _write_index(root, artifacts)
    server, index_url = _serve(root)
    try:
        completed = _run_script(script, index_url, marker)
    finally:
        server.shutdown()
        server.server_close()
    if marker.exists():
        observed = marker.read_text(encoding="utf-8")
        raise AssertionError(
            "substitute release executed during the workflow install\n"
            f"marker: {observed}\n"
            f"exit: {completed.returncode}\n"
            f"stdout:\n{completed.stdout[-4000:]}\n"
            f"stderr:\n{completed.stderr[-4000:]}"
        )


class UnpinnedCiInstallTests(unittest.TestCase):
    def test_workflows_under_test_include_the_unpinned_installs(self) -> None:
        labels = [label for label, _script in _pip_scripts()]
        self.assertIn("build.yml:pyrefly:Install Poetry", labels)
        self.assertIn("build.yml:product-json:Validate product summary", labels)
        self.assertIn("build.yml:docs:Build MkDocs site", labels)

    def test_substituted_direct_release_does_not_run(self) -> None:
        for label, script in _pip_scripts():
            with self.subTest(install=label):
                marker = Path("/tmp") / f"goliath-marker-{label.replace('/', '-').replace(' ', '-').replace(':', '-')}"
                marker.unlink(missing_ok=True)
                artifacts = []
                for requirement in _direct_requirements(script):
                    version = str(requirement.specifier).split("==", 1)[1]
                    filename = f"{_pep503_name(requirement.name)}-{version}.tar.gz"
                    artifacts.append((requirement.name, filename, _sdist_bytes(requirement, marker)))
                _assert_backend_did_not_run(script, artifacts, marker)

    def test_poetry_install_does_not_run_substituted_dependency(self) -> None:
        label, script = _script_by_fragment("pip install poetry")
        marker = Path("/tmp/goliath-marker-poetry-core")
        marker.unlink(missing_ok=True)
        dependency = Requirement("poetry-core==99.0.0")
        # The parent wheel is inert. The dependency sdist is what the floating
        # install of Poetry will build.
        artifacts = [
            (
                "poetry",
                "poetry-99.0.0-py3-none-any.whl",
                _wheel_bytes("poetry", "99.0.0", ["poetry-core"]),
            ),
            (
                "poetry-core",
                "poetry-core-99.0.0.tar.gz",
                _sdist_bytes(dependency, marker),
            ),
        ]
        with self.subTest(install=label):
            _assert_backend_did_not_run(script, artifacts, marker)

    def test_check_jsonschema_install_does_not_run_substituted_dependency(self) -> None:
        label, script = _script_by_fragment("check-jsonschema>=0.29,<1")
        marker = Path("/tmp/goliath-marker-requests")
        marker.unlink(missing_ok=True)
        # The job log resolved requests<3 from check-jsonschema. 2.99.0 is inside that range.
        dependency = Requirement("requests==2.99.0")
        artifacts = [
            (
                "check-jsonschema",
                "check_jsonschema-0.99.0-py3-none-any.whl",
                _wheel_bytes("check-jsonschema", "0.99.0", ["requests<3"]),
            ),
            (
                "requests",
                "requests-2.99.0.tar.gz",
                _sdist_bytes(dependency, marker),
            ),
        ]
        with self.subTest(install=label):
            _assert_backend_did_not_run(script, artifacts, marker)


if __name__ == "__main__":
    unittest.main()

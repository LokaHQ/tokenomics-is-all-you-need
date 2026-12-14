"""Give Strands tools a disposable Harvey LAB workspace."""

import asyncio
import logging
import os
import shlex
import subprocess
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from strands.sandbox.docker import DockerSandbox
from strands.sandbox.errors import SandboxTimeoutError
from strands.sandbox.types import ExecutionResult, StreamChunk

IMAGE = "ghcr.io/harveyai/lab-sandbox@sha256:13aaf4d0ba3fd0436a4f6a0793b3a35473bcc539bcbc079c977b47539e6ba1af"
DOCUMENTS = "/workspace/documents"
OUTPUT = "/workspace/output"
WORKSPACE = "/workspace"
# Defaults from the pinned Harvey LAB sandbox. Container isolation is set below.
CPU_LIMIT = 2
MEMORY_LIMIT = "2g"
PIDS_LIMIT = 256
COMMAND_TIMEOUT = 60
DOCUMENT_PARSE_TIMEOUT = 120
MAX_TOOL_OUTPUT_BYTES = 1024 * 1024
MAX_DELIVERABLE_BYTES = 32 * 1024 * 1024

# Run in the container. Open only regular files and validate the same bytes we export.
_DELIVERABLE = """
import errno, io, os, stat, subprocess, sys, zipfile
from xml.etree import ElementTree

path, limit, operation = sys.argv[1], int(sys.argv[2]), sys.argv[3]

def invalid(message):
    print(message, file=sys.stderr)
    sys.exit(65)

try:
    directory = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(os.path.basename(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
except OSError as error:
    if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EACCES):
        invalid(error.strerror)
    raise
with os.fdopen(fd, 'rb') as source:
    info = os.fstat(source.fileno())
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
        invalid('Expected a nonempty regular file within the size limit')
    data = source.read(limit + 1)
if not 0 < len(data) <= limit:
    invalid('Deliverable exceeded the size limit or became empty')
if path.lower().endswith('.docx'):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            for part, root in (
                ('[Content_Types].xml', '{http://schemas.openxmlformats.org/package/2006/content-types}Types'),
                ('word/document.xml', '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document'),
            ):
                if package.getinfo(part).file_size > limit or ElementTree.fromstring(package.read(part)).tag != root:
                    invalid('Invalid DOCX package')
    except (KeyError, RuntimeError, ValueError, zipfile.BadZipFile, ElementTree.ParseError):
        invalid('Invalid DOCX package')
    try:
        rendered = subprocess.run(
            ['pandoc', '--from=docx', '--to=markdown', '--track-changes=all'],
            input=data, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10,
        )
    except subprocess.TimeoutExpired:
        invalid('DOCX conversion exceeded the validation time limit')
    if rendered.returncode:
        invalid('DOCX could not be read by Pandoc')
if operation == 'export':
    sys.stdout.buffer.write(data)
"""


class SandboxCommandError(RuntimeError):
    """A Docker command exited unsuccessfully."""

    def __init__(self, operation: str, error: subprocess.CalledProcessError) -> None:
        self.returncode = error.returncode
        detail = error.stderr.decode(errors="replace").strip()
        super().__init__(
            f"docker {operation} failed: {detail or f'exit {self.returncode}'}"
        )


def _docker(*args: str, timeout: float = 30, stdin: bytes | None = None) -> bytes:
    try:
        result = subprocess.run(
            ["docker", *args],
            check=True,
            capture_output=True,
            timeout=timeout,
            input=stdin,
        )
    except subprocess.CalledProcessError as exc:
        raise SandboxCommandError(args[0], exc) from exc
    return result.stdout


class WorkspaceSandbox(DockerSandbox):
    """Bound Strands tool calls in the container and stream file writes via stdin."""

    async def execute_streaming(
        self,
        command: str,
        *,
        timeout: float | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        _document_parse: bool = False,
        **kwargs: Any,
    ) -> AsyncGenerator[StreamChunk | ExecutionResult, None]:
        """Run Bash with an in-container deadline and bounded stdout and stderr."""
        limit = DOCUMENT_PARSE_TIMEOUT if _document_parse else COMMAND_TIMEOUT
        seconds = min(limit, timeout) if timeout is not None else limit
        if seconds <= 0:
            raise ValueError("Command timeout must be positive")
        byte_limit = MAX_TOOL_OUTPUT_BYTES + 1
        # Bash waits for the two pipelines, and head limits both streams before Docker sees them.
        script = (
            f"timeout --kill-after=2s {seconds}s bash -lc {shlex.quote(command)} "
            f"2> >(head -c {byte_limit} >&2) | head -c {byte_limit}; "
            'status=${PIPESTATUS[0]}; wait; exit "$status"'
        )
        async for event in super().execute_streaming(
            f"bash -c {shlex.quote(script)}",
            timeout=seconds + 5,
            cwd=cwd,
            env=env,
            **kwargs,
        ):
            if isinstance(event, ExecutionResult):
                if event.exit_code in (124, 137):
                    raise SandboxTimeoutError(seconds, event.stdout, event.stderr)
                if any(
                    len(value.encode()) > MAX_TOOL_OUTPUT_BYTES
                    for value in (event.stdout, event.stderr)
                ):
                    raise ValueError(
                        "Command output exceeded 1 MiB per stream. Narrow the command output."
                    )
            yield event

    async def write_file(self, path: str, content: bytes, **kwargs: Any) -> None:
        """Write via Docker stdin so vended write and edit can handle large files."""
        if len(content) > MAX_DELIVERABLE_BYTES:
            raise ValueError("File content exceeds 32 MiB")
        target = shlex.quote(path)
        command = (
            f'directory=$(dirname -- {target}); mkdir -p -- "$directory" || exit; '
            'temporary=$(mktemp -- "$directory/.write.XXXXXXXX") || exit; '
            """trap 'rm -f -- "$temporary"' EXIT; """
            f'cat > "$temporary" && mv -fT -- "$temporary" {target}'
        )
        await asyncio.to_thread(
            _docker,
            "exec",
            "-i",
            "--",
            self.container,
            "timeout",
            "--kill-after=2s",
            f"{COMMAND_TIMEOUT}s",
            "bash",
            "-c",
            command,
            timeout=COMMAND_TIMEOUT + 5,
            stdin=content,
        )


async def parse_document(
    sandbox: DockerSandbox, extension: str, path: str
) -> ExecutionResult:
    """Run Harvey's image parser with its document-reading deadline."""
    return await sandbox.execute(
        f"parse-doc {shlex.quote(extension)} {shlex.quote(path)}",
        timeout=DOCUMENT_PARSE_TIMEOUT,
        _document_parse=True,
    )


@contextmanager
def workspace(
    documents: Path, skills: Path, image: str = IMAGE
) -> Iterator[DockerSandbox]:
    """Run tools in an offline container with read-only source documents.

    Args:
        documents: Local directory containing the task's source documents.
        skills: Local directory containing the harness's document skills.
        image: Local Harvey LAB sandbox image reference.

    Yields:
        The Strands Docker sandbox bound to the running container.
    """
    name = f"tokenomics-harness-1-{uuid4().hex}"
    user = f"{os.getuid()}:{os.getgid()}" if os.getuid() else "65534:65534"
    try:
        _docker(
            "run",
            "--detach",
            "--rm",
            "--pull=never",
            "--init",
            "--name",
            name,
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user",
            user,
            "--read-only",
            f"--memory={MEMORY_LIMIT}",
            f"--cpus={CPU_LIMIT}",
            f"--pids-limit={PIDS_LIMIT}",
            "--tmpfs",
            "/workspace:rw,nosuid,nodev,size=384m,mode=1777",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,size=256m,mode=1777",
            "--mount",
            f"type=bind,source={documents},target={DOCUMENTS},readonly",
            "--mount",
            f"type=bind,source={skills},target=/workspace/skills,readonly",
            "--workdir",
            WORKSPACE,
            "--env",
            "HOME=/tmp",
            "--env",
            f"WORKSPACE_DIR={WORKSPACE}",
            "--env",
            f"DOCUMENTS_DIR={DOCUMENTS}",
            "--env",
            f"OUTPUT_DIR={OUTPUT}",
            "--entrypoint",
            "/bin/sleep",
            "--",
            image,
            "infinity",
        )
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        # A timed-out Docker client may have created the named container already.
        _remove_container(name)
        raise RuntimeError(
            f"Could not start sandbox {image}. Check Docker and pull the image."
        ) from exc
    try:
        _docker("exec", "--", name, "mkdir", "-m", "700", OUTPUT)
        yield WorkspaceSandbox(name, working_dir=WORKSPACE)
    finally:
        _remove_container(name)


def _remove_container(name: str) -> None:
    try:
        _docker("rm", "--force", "--", name)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        if "No such container" not in str(exc):
            logging.getLogger(__name__).warning("Could not remove %s: %s", name, exc)


def check_deliverables(
    sandbox: DockerSandbox,
    filenames: tuple[str, ...],
    output_dir: Path | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Validate deliverables and optionally export the bytes that passed validation.

    Args:
        sandbox: Active Strands sandbox for the run.
        filenames: Validated deliverable basenames from task.json.
        output_dir: Host output directory. Omit for validation only.

    Returns:
        Work-product errors and infrastructure errors, respectively, keyed by filename.
    """
    invalid = {}
    infrastructure = {}
    for filename in filenames:
        try:
            data = _docker(
                "exec",
                "--",
                sandbox.container,
                "timeout",
                "--kill-after=2s",
                "15s",
                "python",
                "-I",
                "-c",
                _DELIVERABLE,
                f"{OUTPUT}/{filename}",
                str(MAX_DELIVERABLE_BYTES),
                "export" if output_dir is not None else "check",
                timeout=20,
            )
            if output_dir is not None:
                (output_dir / filename).write_bytes(data)
        except SandboxCommandError as exc:
            errors = invalid if exc.returncode == 65 else infrastructure
            errors[filename] = str(exc)
        except (OSError, subprocess.TimeoutExpired) as exc:
            infrastructure[filename] = str(exc)
    return invalid, infrastructure


def read_docx(path: Path) -> str:
    """Extract Markdown from a Word deliverable in an offline Pandoc container.

    Args:
        path: Local path to the deliverable, streamed to the container.

    Returns:
        Pandoc's Markdown output with tracked changes preserved.
    """
    with path.open("rb") as source:
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--pull=never",
                "--network=none",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--read-only",
                "--user=65534:65534",
                "--memory=512m",
                "--pids-limit=64",
                "--mount",
                f"type=bind,source={Path(__file__).with_name('docx_text.py').resolve()},target=/docx_text.py,readonly",
                "--entrypoint",
                "python",
                "--",
                IMAGE,
                "-I",
                "/docx_text.py",
            ],
            stdin=source,
            capture_output=True,
            timeout=60,
        )
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip())
    return result.stdout.decode("utf-8")

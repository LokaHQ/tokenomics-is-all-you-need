FROM --platform=$BUILDPLATFORM python:3.12-slim-trixie AS pandoc
ARG TARGETARCH
RUN python - <<'PYTHON'
import hashlib, os, tarfile, urllib.request
arch = os.environ["TARGETARCH"]
# SHA-256 digests published by jgm/pandoc for the 3.11 release.
expected = {
    "amd64": "37edb3bbcf722f921a009941bf5874e2e0c09263226c9b4a2d980788cb062ab6",  # pragma: allowlist secret
    "arm64": "56ed5566ec41d22ec9ee0704e6ac0b98ba102e92384efd5306173a22d314c79a",  # pragma: allowlist secret
}[arch]
urllib.request.urlretrieve(f"https://github.com/jgm/pandoc/releases/download/3.11/pandoc-3.11-linux-{arch}.tar.gz", "pandoc.tgz")
with open("pandoc.tgz", "rb") as stream:
    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
        raise ValueError("Pandoc checksum mismatch")
with tarfile.open("pandoc.tgz") as bundle:
    bundle.extract("pandoc-3.11/bin/pandoc", filter="data")
PYTHON

# Resolve target wheels on the builder, including when deploying from x86.
FROM --platform=$BUILDPLATFORM ghcr.io/astral-sh/uv:0.11.29 AS uv
FROM --platform=$BUILDPLATFORM python:3.12-slim-trixie AS deps
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
ARG TARGETARCH
RUN case "$TARGETARCH" in \
      arm64) platform=aarch64-unknown-linux-gnu ;; \
      amd64) platform=x86_64-unknown-linux-gnu ;; \
      *) exit 1 ;; \
    esac && uv sync --locked --only-group runtime --no-install-project --no-cache \
      --no-build --python-platform "$platform"

FROM python:3.12-slim-trixie
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=pandoc /pandoc-3.11/bin/pandoc /usr/local/bin/pandoc
COPY --from=deps /app/.venv /app/.venv
COPY hosting/__init__.py hosting/app.py hosting/
COPY evaluation/__init__.py evaluation/agent_records.py evaluation/telemetry.py evaluation/
COPY sandbox/__init__.py sandbox/sandbox.py sandbox/
COPY harnesses/harness-4/run.py harnesses/harness-4/tools.py harnesses/harness-4/
COPY harnesses/harness-4/skills/LICENSE harnesses/harness-4/skills/
COPY harnesses/harness-4/skills/docx/scripts/validate.py harnesses/harness-4/skills/docx/scripts/
COPY harnesses/harness-5/run.py harnesses/harness-5/evidence.py harnesses/harness-5/system_prompt.md harnesses/harness-5/
USER 10001:10001
EXPOSE 8080
CMD ["uvicorn", "hosting.app:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]

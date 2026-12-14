# Sandbox

[sandbox.py](sandbox.py) owns the pinned Harvey LAB image reference, Docker
container lifecycle, deliverable export, and Word extraction for evaluation.
The [harness](../harnesses/harness-1/README.md) uses Strands `DockerSandbox`
for agent tool calls. The [evaluator](../evaluation/run_eval.py) uses a short-lived Pandoc
container from the same image and streams in the Word file over stdin.

Both containers run without network access, with dropped capabilities and a
read-only root filesystem. The harness mounts task documents and skill scripts
read-only. Scratch files and output stay in the container's temporary workspace
until the harness copies expected deliverables into `results/`.

## Harvey LAB parity

The agent sandbox matches the pinned Harvey LAB defaults of two CPUs, 2 GiB
of memory, and 256 processes. It starts commands in a Bash login shell with
a 60-second command limit and a separate 120-second limit for document
parsing. Both deadlines are enforced inside the container. New run configs
record the limits so comparisons can detect differences between runs.

Harvey uses rootless Podman and host-backed scratch and output directories.
This repo uses Strands `DockerSandbox` with disposable scratch and output
in the container. Docker output is bounded, and file writes stream over
stdin. The evaluator preserves tracked changes and adds referenced Word
comments that Pandoc omits.

The default image comes from Harvey LAB and includes `parse-doc`, Pandoc, and
the document tools used by the skill scripts. Pull the pinned image before
running a task or evaluating Word output.

```bash
docker pull ghcr.io/harveyai/lab-sandbox@sha256:13aaf4d0ba3fd0436a4f6a0793b3a35473bcc539bcbc079c977b47539e6ba1af
```

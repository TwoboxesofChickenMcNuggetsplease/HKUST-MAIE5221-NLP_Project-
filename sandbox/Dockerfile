# Sandbox image for MACP tool execution.
#
# Build (pin the resulting digest in the acceptance record):
#   docker build -t macp-sandbox:week2 sandbox/
#   docker image inspect macp-sandbox:week2 --format '{{index .RepoDigests 0}}'
#
# The runtime never installs packages: the container has no network namespace.
# Only the interpreter and the test runner are present.

FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN pip install --no-cache-dir "pytest>=8,<9" \
    && rm -rf /root/.cache /var/lib/apt/lists/* /tmp/*

# The base image already provides uid/gid 65534 (nobody/nogroup). Running as
# that identity is also enforced on the command line, so a misconfigured image
# cannot silently run as root.
USER 65534:65534

WORKDIR /workspace

# No shell entrypoint: the executor supplies an argv vector and wraps it in a
# fixed `sh -c 'exec "$@" ...'` only to separate stdout from stderr.
ENTRYPOINT []
CMD ["python", "-I", "-B"]

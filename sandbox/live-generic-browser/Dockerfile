# Optional image for the generic workbench's isolated browser checks only.
# Build from this directory, then configure the image by its local RepoDigest.
FROM python:3.11-slim-bookworm

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/workbench-browsers \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN python -m pip install --no-cache-dir --disable-pip-version-check playwright==1.61.0
RUN python -m playwright install --with-deps --only-shell chromium

USER 65534:65534
WORKDIR /workspace
ENTRYPOINT []
CMD ["python", "-I", "-B"]

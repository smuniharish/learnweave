# LearnWeave validation image: builds the wheel, installs it into a slim non-root runtime and, by default, runs an offline end-to-end example.
#
#   podman build --file Containerfile --tag learnweave .
#   podman run --rm --network none learnweave

FROM ghcr.io/astral-sh/uv:0.13.16@sha256:488e75ba65047599c459e8bc42e4c9a9d5038b8ef56e606d0f14db2e73b86aeb AS uv

FROM python:3.14-slim-trixie@sha256:080b4f1282edb604b21e61dfca35d1d215ed6cd1c17de27ccfc34e6fadc4ee49 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv build --wheel --out-dir /dist \
    && uv venv /opt/learnweave \
    && uv pip install --python /opt/learnweave/bin/python /dist/learnweave-*.whl

FROM python:3.14-slim-trixie@sha256:080b4f1282edb604b21e61dfca35d1d215ed6cd1c17de27ccfc34e6fadc4ee49
RUN useradd --create-home --uid 10001 learnweave
COPY --from=build /opt/learnweave /opt/learnweave
COPY --chown=learnweave:learnweave examples /home/learnweave/examples
ENV PATH=/opt/learnweave/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER learnweave
WORKDIR /home/learnweave
CMD ["python", "examples/http_503_recovery.py"]

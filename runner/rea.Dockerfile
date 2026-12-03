# Optional reverse-engineering runner. It extends the existing kafkallm REA
# sandbox (REA, Ghidra, JDK, Node, Kuna, JADX, Frida, apktool, ...) with the
# Nestling runner and the pinned Goose release used by the standard image.
#
# Build from the repository root:
#   docker build -f runner/rea.Dockerfile \
#     --build-arg NESTLING_RUNNER_IMAGE=localhost:5001/nestling-runner:dev \
#     -t localhost:5001/nestling-runner-rea:dev runner/
#
# The image is large (several GiB) and needs a WorkerPool with more memory
# than the standard runner. See deploy/substrate/11-worker-pool-rea.yaml.
ARG REA_BASE_IMAGE=localhost/gaensestall-rea-job:latest
ARG NESTLING_RUNNER_IMAGE=localhost:5001/nestling-runner:latest

FROM ${NESTLING_RUNNER_IMAGE} AS nestling-runner

FROM ${REA_BASE_IMAGE}

USER root

COPY runner.py agent.py /opt/nestling/
COPY --from=nestling-runner /usr/local/bin/goose /usr/local/bin/goose

# The REA base image is root-oriented. Nestling only needs read access to the
# tool tree; keep the job process unprivileged inside the microVM.
RUN useradd --create-home --uid 10001 runner \
    && mkdir -p /workspace /opt/nestling \
    && chown -R runner:runner /workspace /opt/nestling \
    && chmod 0755 /usr/local/bin/goose

USER 10001
WORKDIR /workspace

ENV HOME=/workspace \
    NESTLING_GOOSE_BIN=/usr/local/bin/goose \
    NESTLING_GOOSE_EXTENSIONS=rea:/opt/gaensestall/rea-mcp \
    NESTLING_GOOSE_SKILLS_DIR=/opt/gaensestall/sandbox-skills \
    PYTHONUNBUFFERED=1

EXPOSE 8080
ENTRYPOINT ["python3", "/opt/nestling/runner.py"]

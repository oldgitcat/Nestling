# Nestling job runner with goose.
#
# goose is installed from its official Linux release at build time. The image
# therefore needs network access while building; the running sandbox needs
# none beyond the model endpoint.
FROM python:3.12-slim

ARG GOOSE_VERSION=1.60.2
ARG GOOSE_ARCH=x86_64-unknown-linux-gnu

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && curl -fsSL "https://github.com/aaif-goose/goose/releases/download/v${GOOSE_VERSION}/goose-${GOOSE_ARCH}.tar.gz" \
    | tar -xz -C /usr/local/bin \
 && chmod 0755 /usr/local/bin/goose \
 && apt-get purge -y curl \
 && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 runner \
 && mkdir -p /workspace /opt/nestling \
 && chown -R runner:runner /workspace /opt/nestling

COPY runner.py agent.py /opt/nestling/

USER 10001
WORKDIR /workspace

# Fail the build if goose is not usable.
RUN goose --version

EXPOSE 8080
ENTRYPOINT ["python3", "/opt/nestling/runner.py"]

# Nestling application image: FastAPI UI/API, DBOS worker and the
# kubectl-ate client used by the Substrate adapter.
#
# The build context must contain the compiled kubectl-ate binary at
# bin/kubectl-ate (see docs/OPERATIONS.md).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY nestling /app/nestling
COPY bin/kubectl-ate /usr/local/bin/kubectl-ate

RUN chmod 0755 /usr/local/bin/kubectl-ate \
 && useradd --uid 10001 --create-home app

USER 10001
EXPOSE 8080

CMD ["uvicorn", "nestling.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]

PYTHON ?= .venv/bin/python
REGISTRY ?= localhost:5001
TAG ?= dev
KUBECTL_ATE ?= bin/kubectl-ate
REA_BASE_IMAGE ?= localhost/gaensestall-rea-job:latest

.PHONY: help test lint app-image runner-image runner-rea-image images disable-prometheus

help:
	@printf '%s\n' \
		'  make test          PostgreSQL-Testcontainer starten, Tests ausführen, Container stoppen' \
		'  make lint          Ruff und git diff --check' \
		'  make app-image     App-Image bauen/pushen und Digest ausgeben' \
		'  make runner-image  Runner-Image bauen/pushen und Digest ausgeben' \
		'  make runner-rea-image  Optionales REA-Runner-Image bauen/pushen' \
		'  make images        App- und Standard-Runner bauen/pushen' \
		'  make disable-prometheus  Substrates Prometheus in otel-system entfernen'

test:
	@docker rm -f nestling-test-pg >/dev/null 2>&1 || true
	@docker run -d --rm --name nestling-test-pg \
		-e POSTGRES_USER=nestling -e POSTGRES_PASSWORD=nestling -e POSTGRES_DB=nestling \
		-p 55432:5432 postgres:18-alpine >/dev/null
	@trap 'docker stop nestling-test-pg >/dev/null 2>&1 || true' EXIT; \
		for i in $$(seq 1 30); do \
			docker exec nestling-test-pg pg_isready -U nestling -d nestling >/dev/null 2>&1 && break; \
			sleep 1; \
		done; \
		NESTLING_TEST_POSTGRES_URL=postgresql://nestling:nestling@127.0.0.1:55432/nestling \
			$(PYTHON) -m pytest -q

lint:
	$(PYTHON) -m ruff check --select I,F nestling runner tests
	git diff --check

disable-prometheus:
	kubectl apply --server-side --field-manager=nestling-observability --force-conflicts \
		-f deploy/observability/substrate/disable-prometheus.yaml
	kubectl -n otel-system delete deploy/prometheus svc/prometheus --ignore-not-found

app-image:
	@test -x $(KUBECTL_ATE) || { \
		echo "missing $(KUBECTL_ATE); build it with:"; \
		echo "  (cd substrate && CGO_ENABLED=0 go build -o ../$(KUBECTL_ATE) ./cmd/kubectl-ate)"; \
		exit 1; \
	}
	docker build -f docker/app.Dockerfile -t $(REGISTRY)/nestling-app:$(TAG) .
	docker push $(REGISTRY)/nestling-app:$(TAG)
	docker inspect --format='{{index .RepoDigests 0}}' $(REGISTRY)/nestling-app:$(TAG)

runner-image:
	docker build -f docker/runner.Dockerfile --build-arg GOOSE_VERSION=1.60.2 \
		-t $(REGISTRY)/nestling-runner:$(TAG) runner/
	docker push $(REGISTRY)/nestling-runner:$(TAG)
	docker inspect --format='{{index .RepoDigests 0}}' $(REGISTRY)/nestling-runner:$(TAG)

runner-rea-image: runner-image
	docker build -f runner/rea.Dockerfile \
		--build-arg REA_BASE_IMAGE=$(REA_BASE_IMAGE) \
		--build-arg NESTLING_RUNNER_IMAGE=$(REGISTRY)/nestling-runner:$(TAG) \
		-t $(REGISTRY)/nestling-runner-rea:$(TAG) runner/
	docker push $(REGISTRY)/nestling-runner-rea:$(TAG)
	docker inspect --format='{{index .RepoDigests 0}}' $(REGISTRY)/nestling-runner-rea:$(TAG)

images: app-image runner-image

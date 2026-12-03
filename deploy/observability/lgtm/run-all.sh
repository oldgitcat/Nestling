#!/usr/bin/env bash
# Start the Grafana LGTM components that Nestling uses. Tempo, Pyroscope and
# the image's collector are not started: traces live in Jaeger, profiles are
# unused, and the Substrate collector sends logs directly to Loki.
#
# The container runs this script directly, so it owns supervision: when any
# component exits the stack stops and Kubernetes restarts the pod.
set -euo pipefail

cd /otel-lgtm

pids=()
start() {
	"$@" &
	pids+=("$!")
}

cleanup() {
	trap - TERM INT
	if ((${#pids[@]})); then
		kill -TERM "${pids[@]}" 2>/dev/null || true
		wait "${pids[@]}" 2>/dev/null || true
	fi
}
trap 'cleanup; exit 0' TERM INT

start ./run-grafana.sh
start ./run-loki.sh
start ./run-prometheus.sh

status=0
wait -n || status=$?
echo "A component exited with status ${status}; stopping the stack." >&2
cleanup
exit "${status}"

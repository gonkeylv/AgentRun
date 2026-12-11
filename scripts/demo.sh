#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEMO_DIR="${AGENTRUN_DEMO_DIR:-$HOME/agentrun-demo}"
rm -rf "$DEMO_DIR"
mkdir -p "$DEMO_DIR"

echo "=== 1. Docker Sandbox Health & Cleanup Check ==="
agentrun sandbox-check

echo ""
echo "=== 2. Durable End-to-End Run (Replay Mode) ==="
agentrun run \
  --data-dir "$DEMO_DIR/single" \
  --input "$REPO_ROOT/examples/orders_sample.csv" \
  --output "$DEMO_DIR/single_out" \
  --request-key "demo-single-001" \
  --mode replay \
  --plan "$REPO_ROOT/examples/orders_replay_plan.json"

echo ""
echo "=== 3. Real Crash (os._exit 137) & Recovery Demo ==="
SUBMIT_JSON=$(agentrun submit \
  --data-dir "$DEMO_DIR/crash" \
  --input "$REPO_ROOT/examples/orders_sample.csv" \
  --output "$DEMO_DIR/crash_out" \
  --request-key "demo-crash-001")
RUN_ID=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])['run_id'])" "$SUBMIT_JSON")
echo "Submitted run_id=$RUN_ID; injecting crash after tool_call on step_2_analyze..."

set +e
agentrun resume \
  --data-dir "$DEMO_DIR/crash" \
  --run-id "$RUN_ID" \
  --mode replay \
  --plan "$REPO_ROOT/examples/orders_replay_plan.json" \
  --fault-point after_tool_call_before_tool_result \
  --fault-step step_2_analyze
CRASH_CODE=$?
set -e
echo "Worker 1 crashed with exit code: $CRASH_CODE"

echo "Resuming run_id=$RUN_ID in a fresh worker process (self-healing + checkpoint skip)..."
agentrun resume \
  --data-dir "$DEMO_DIR/crash" \
  --run-id "$RUN_ID" \
  --mode replay \
  --plan "$REPO_ROOT/examples/orders_replay_plan.json"

diff -u "$DEMO_DIR/single_out/report.json" "$DEMO_DIR/crash_out/report.json"
echo "[OK] Recovered report.json matches no-fault baseline byte-for-byte."

echo ""
echo "=== 4. Multi-Worker Queue Drain (2 Workers, 4 Tasks) ==="
for i in 1 2 3 4; do
  agentrun submit \
    --data-dir "$DEMO_DIR/pool" \
    --input "$REPO_ROOT/examples/orders_sample.csv" \
    --output "$DEMO_DIR/pool_out/task_$i" \
    --request-key "demo-pool-$i" >/dev/null
done

agentrun worker --data-dir "$DEMO_DIR/pool" --worker-id demo-w1 --until-idle --mode replay --plan "$REPO_ROOT/examples/orders_replay_plan.json" &
P1=$!
agentrun worker --data-dir "$DEMO_DIR/pool" --worker-id demo-w2 --until-idle --mode replay --plan "$REPO_ROOT/examples/orders_replay_plan.json" &
P2=$!
wait "$P1" "$P2"

echo ""
echo "=== Demo Complete (0 leaked containers check) ==="
docker ps -a --filter label=agentrun.managed=true --format '{{.Names}}'

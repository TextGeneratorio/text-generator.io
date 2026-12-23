#!/bin/bash
# sudo bash rollout.sh            apply branch diff to the live checkout, restart :9085 then :9083
# sudo bash rollout.sh rollback   restore the saved files and restart
set -euo pipefail
WT=$(cd "$(dirname "$0")/../.." && pwd)
LIVE=${LIVE:-/nvme0n1-disk/code/text-generator.io}
BASE=e7271ef
D=questions/inference_server
SAVE=$LIVE/.kokoro-20261222.bak
as() { sudo -u administrator "$@"; }
restart() {
  systemctl restart text-generator-tts-gpu.service
  for _ in $(seq 90); do
    curl -fsS -m2 http://127.0.0.1:9085/health 2>/dev/null | grep -q '"kokoro":true' && break; sleep 1
  done
}
synth() {
  curl -fsS -m20 -o /dev/null -w '%{http_code} %{size_download} %{time_total}s\n' http://127.0.0.1:9085/synth \
    -H 'content-type: application/json' \
    -d '{"text":"The kettle is on, come and sit by the fire.","voice":"af_nicole","speed":1,"language":"en","steps":5}'
}
rollback() {
  as cp "$SAVE/kokoro.py" "$LIVE/$D/kokoro.py"; as rm -f "$LIVE/$D/kokoro_fast.py"; restart; synth
}
if [ "${1:-}" = rollback ]; then rollback; exit; fi
as git -C "$WT" show "$BASE:$D/kokoro.py" | cmp - "$LIVE/$D/kokoro.py" || { echo "live kokoro.py changed since $BASE; re-diff first" >&2; exit 1; }
as mkdir -p "$SAVE"; as cp "$LIVE/$D/kokoro.py" "$SAVE/"
as cp "$WT/$D/kokoro.py" "$WT/$D/kokoro_fast.py" "$LIVE/$D/"
restart
if ! { synth && synth && synth; }; then echo "failed; rolling back" >&2; rollback; exit 1; fi
systemctl restart text-generator-inference.service   # 16-bit WAV (daadd52)
for _ in $(seq 120); do curl -fsS -m2 -o /dev/null http://127.0.0.1:9083/liveness_check 2>/dev/null && { echo ":9083 up"; exit; }; sleep 1; done
echo ":9083 not answering /liveness_check yet; check systemctl status text-generator-inference" >&2; exit 1

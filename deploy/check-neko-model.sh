#!/usr/bin/env bash
set -euo pipefail

# Existing Pi service publishes the private model port on loopback.
container=neko-qwen4b
actual=$(docker port "$container" 8080/tcp)
if [[ "$actual" != '127.0.0.1:18184' ]]; then
  echo 'Expected neko-qwen4b port 8080/tcp to be published only at 127.0.0.1:18184.' >&2
  exit 1
fi

api=http://127.0.0.1:18184
fetch() { curl --noproxy '*' --fail --silent --show-error --max-time 20 "$@"; }
fetch "$api/v1/models" | python3 -c '
import json, sys
assert any(model["id"] == "neko-4b" or "neko-4b" in model.get("aliases", []) for model in json.load(sys.stdin)["data"]), "neko-4b is missing"
'
fetch "$api/apply-template" -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"안녕"}]}' |
  python3 -c 'import json, sys; print(json.dumps({"content": json.load(sys.stdin)["prompt"], "add_special": True, "parse_special": True}))' |
  fetch "$api/tokenize" -H 'Content-Type: application/json' --data-binary @- |
  python3 -c 'import json, sys; assert json.load(sys.stdin)["tokens"], "Tokenizer returned no tokens"'

echo 'neko-4b loopback endpoint and tokenizer are ready.'

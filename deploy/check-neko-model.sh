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
fetch "$api/props" | python3 -c '
import json, sys
ctx = json.load(sys.stdin)["default_generation_settings"]["n_ctx"]
print(f"Actual llama.cpp context: {ctx}")
'
docker inspect "$container" | python3 -c '
import json, sys
from pathlib import Path
container = json.load(sys.stdin)[0]
config = container["Config"]
env = dict(item.split("=", 1) for item in config.get("Env", []) if "=" in item)
cache_ram = int(env.get("LLAMA_ARG_CACHE_RAM", "8192"))
args = config.get("Cmd") or []
for index, arg in enumerate(args):
    option, sep, value = arg.partition("=")
    if option in ("--cache-ram", "-cram"):
        cache_ram = int(value if sep else args[index + 1])
limit = container["HostConfig"]["Memory"]
swap_limit = container["HostConfig"]["MemorySwap"]
print(f"Docker memory limit: {limit // 1048576} MiB, memory+swap limit: {swap_limit // 1048576} MiB, RAM prompt cache limit: {cache_ram} MiB")
pid = container["State"]["Pid"]
try:
    path = next(line[3:] for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines() if line.startswith("0::"))
    group = Path("/sys/fs/cgroup") / path.lstrip("/")
    current = int((group / "memory.current").read_text())
    peak = int((group / "memory.peak").read_text())
    stats = dict(line.split() for line in (group / "memory.stat").read_text().splitlines())
    events = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
    anon_mib = int(stats["anon"]) / 1048576
    file_mib = int(stats["file"]) / 1048576
    print(f"cgroup current: {current / 1048576:.1f} MiB, peak: {peak / 1048576:.1f} MiB, anon: {anon_mib:.1f} MiB, file: {file_mib:.1f} MiB, events: {events}")
    if limit and limit - current < 256 * 1048576:
        print("WARNING: cgroup headroom is below 256 MiB; defer extra inference tests until memory is stable.", file=sys.stderr)
        sys.exit(2)
except (OSError, ValueError, StopIteration, KeyError):
    print("cgroup v2 memory details unavailable", file=sys.stderr)
if limit and (cache_ram < 0 or cache_ram * 1048576 >= limit):
    print("WARNING: RAM prompt cache limit exceeds available container headroom. Pi 5 OOM was observed with this configuration. Evaluate a bounded RAM cache before repeated long-document inference.", file=sys.stderr)
'
fetch "$api/apply-template" -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"안녕"}]}' |
  python3 -c 'import json, sys; print(json.dumps({"content": json.load(sys.stdin)["prompt"], "add_special": True, "parse_special": True}))' |
  fetch "$api/tokenize" -H 'Content-Type: application/json' --data-binary @- |
  python3 -c 'import json, sys; assert json.load(sys.stdin)["tokens"], "Tokenizer returned no tokens"'

echo 'THION Lumen upstream (neko-4b) and tokenizer are ready.'

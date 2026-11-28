#!/usr/bin/env bash
# Download the free ledger + records for a dataset into data/<dataset>/ (0 metered units).
# Same layout as the backend's POST /admin/ingest/<dataset>: raw/, ledger/, records/.
# Usage: ./scripts/download.sh practice
set -euo pipefail

dataset="${1:-}"
if [[ ! "$dataset" =~ ^[a-z0-9_]{1,32}$ ]]; then
  echo "usage: $0 <dataset>   (lowercase letters, digits, underscore)" >&2
  exit 2
fi

root="$(cd "$(dirname "$0")/.." && pwd)"
base_url="${AUDIT_BASE_URL:-https://audit-clue.exe.xyz}"
dir="$root/data/$dataset"
mkdir -p "$dir/raw" "$dir/ledger" "$dir/records"

# token is optional for downloads; read it from .env without echoing it
auth=()
if [[ -f "$root/.env" ]]; then
  token="$(grep -E '^AUDIT_TOKEN=' "$root/.env" | head -1 | cut -d= -f2- || true)"
  [[ -n "${token:-}" ]] && auth=(-H "Authorization: Bearer $token")
fi

for id in ledger records; do
  out="$dir/raw/$id.download"
  echo "GET /api/$dataset/downloads/$id"
  curl -fsS --proto '=https' "${auth[@]}" -o "$out" "$base_url/api/$dataset/downloads/$id"
  case "$(head -c 2 "$out" | xxd -p)" in
    1f8b) gunzip -c "$out" > "$dir/ledger/$id.csv" ;;
    504b) rm -rf "$dir/records"; mkdir -p "$dir/records"; unzip -q -o "$out" -d "$dir/records" ;;
    *)    cp "$out" "$dir/ledger/$id.csv" ;;
  esac
done
echo "done: $dir  (load it with: curl -X POST http://127.0.0.1:8000/admin/ingest/$dataset)"

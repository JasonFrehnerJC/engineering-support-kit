#!/usr/bin/env bash
set -euo pipefail

adapter_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
kit_root="$(cd "$adapter_dir/../.." && pwd)"

exec python3 "$kit_root/scripts/support-kit" "$@"


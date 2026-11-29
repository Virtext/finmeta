#!/bin/sh
# Print one version's section of CHANGELOG.md (without its "## [x.y.z]" heading).
# Fails when the section is missing or empty, so a release never ships without notes.
# Usage: scripts/release-notes.sh 2.1.0 [CHANGELOG.md]
set -eu
v="$1"; file="${2:-CHANGELOG.md}"
out=$(awk -v v="$v" '
  index($0, "## [" v "]") == 1 { on = 1; next }
  on && /^## /                 { exit }
  on                           { print }
' "$file" | sed -e '/./,$!d')
[ -n "$out" ] || { echo "CHANGELOG.md has no notes for $v" >&2; exit 1; }
printf '%s\n' "$out"

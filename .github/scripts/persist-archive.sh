#!/usr/bin/env bash
set -euo pipefail

archive="$RUNNER_TEMP/spritradar-archive"
parent_file="$RUNNER_TEMP/spritradar-history-parent"
if [[ -z "$(find "$archive" -type f -print -quit)" ]]; then
  exit 0
fi
export GIT_INDEX_FILE="$RUNNER_TEMP/spritradar-history-index"
git --work-tree="$archive" add -f -A
tree=$(git write-tree)
parent=()
if [[ -f "$parent_file" ]]; then
  previous=$(cat "$parent_file")
  if [[ "$tree" == "$(git rev-parse "$previous^{tree}")" ]]; then
    exit 0
  fi
  parent=(-p "$previous")
fi
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
commit=$(git commit-tree "$tree" "${parent[@]}" -m "Archive station observations (run $GITHUB_RUN_ID)")
git push origin "$commit:refs/heads/data-history"
printf '%s\n' "$commit" > "$parent_file"

#!/usr/bin/env bash
# Commit and publish only validated platform cover images.
#
# This script is intentionally conservative: it validates the shared English
# set again, refuses symlinked covers, stages only the known cover directory,
# refuses any other path, never force-pushes, and rebases onto the latest
# origin/main before each push attempt so concurrent repository work is preserved.
set -euo pipefail

PUBLISH_DIR="live-platforms/covers"
ALLOWED_PATH_REGEX='^live-platforms/covers/(BBC|ITV|Channel-4|AMC|FX)\.jpg$'

repo_root="$(git rev-parse --show-toplevel)"
cd "$repo_root"

branch="$(git symbolic-ref --short -q HEAD || true)"
if [ "$branch" != "main" ]; then
  echo "Refusing to publish from '${branch:-detached HEAD}'; expected main." >&2
  exit 1
fi

# Never publish unrelated local commits that are not already on origin/main.
git fetch --quiet origin main
if ! git merge-base --is-ancestor HEAD origin/main; then
  echo "Refusing to publish: local main has commits that are not on origin/main." >&2
  exit 1
fi

if [ ! -d "$PUBLISH_DIR" ]; then
  echo "Refusing to publish: $PUBLISH_DIR is missing." >&2
  exit 1
fi

# Refuse symlinked directories or cover files before anything can follow them.
symlinked_paths="$(find "$PUBLISH_DIR" -type l -print)"
if [ -n "$symlinked_paths" ]; then
  echo "Refusing to publish symlinked cover paths:" >&2
  printf '%s\n' "$symlinked_paths" >&2
  exit 1
fi

# A tracked symlink must not be turned into a regular file by a refresh.
tracked_symlinks="$(git ls-files -s -- "$PUBLISH_DIR" | awk '$1 == "120000" { print $4 }')"
if [ -n "$tracked_symlinks" ]; then
  echo "Refusing to publish tracked symlink entries:" >&2
  printf '%s\n' "$tracked_symlinks" >&2
  exit 1
fi

# Independent gate over the exact files that would be committed.
python3 live-platforms/validate_covers.py "$PUBLISH_DIR"

# Snapshot the index so a refusal after staging can restore it without touching
# the working tree or any pre-existing staged changes.
index_path="$(git rev-parse --git-path index)"
index_backup="$(mktemp "${TMPDIR:-/tmp}/nuvio-live-platforms-index.XXXXXX")"
cp "$index_path" "$index_backup"
index_staged=0
committed=0
restore_index() {
  if [ "$index_staged" -eq 1 ] && [ "$committed" -eq 0 ]; then
    if ! cmp -s "$index_path" "$index_backup"; then
      cp "$index_backup" "$index_path"
      echo "Restored the index after refusing to publish." >&2
    fi
  fi
  rm -f "$index_backup" || true
}
trap restore_index EXIT

index_staged=1
git add -- "$PUBLISH_DIR"

# Re-check after staging in case a symlink appeared between validation and add.
staged_symlinks="$(git ls-files -s -- "$PUBLISH_DIR" | awk '$1 == "120000" { print $4 }')"
if [ -n "$staged_symlinks" ]; then
  echo "Refusing to publish staged symlink entries:" >&2
  printf '%s\n' "$staged_symlinks" >&2
  exit 1
fi

if git -c diff.renames=false diff --cached --quiet -- "$PUBLISH_DIR"; then
  echo "No cover image changes to publish."
  index_staged=0
  exit 0
fi

# No deletions: a refresh must only replace or add the five covers.
deleted="$(git -c diff.renames=false diff --cached --diff-filter=D --name-only -- "$PUBLISH_DIR")"
if [ -n "$deleted" ]; then
  echo "Refusing to publish deletions:" >&2
  printf '%s\n' "$deleted" >&2
  exit 1
fi

# Every staged path must be one of the five known cover files.
staged="$(git -c diff.renames=false diff --cached --name-only -- "$PUBLISH_DIR")"
unexpected="$(printf '%s\n' "$staged" | grep -Ev "$ALLOWED_PATH_REGEX" || true)"
if [ -n "$unexpected" ]; then
  echo "Refusing to publish unexpected paths:" >&2
  printf '%s\n' "$unexpected" >&2
  exit 1
fi

# Nothing outside the cover directory may be staged in this workflow.
outside="$(git -c diff.renames=false diff --cached --name-only | grep -Ev '^live-platforms/covers/' || true)"
if [ -n "$outside" ]; then
  echo "Refusing to commit because unexpected paths are staged:" >&2
  printf '%s\n' "$outside" >&2
  exit 1
fi

# The rest of the tree must be clean so the later rebase cannot be blocked.
if ! git -c diff.renames=false diff --quiet; then
  echo "Refusing to publish: tracked files outside the cover set are modified." >&2
  git -c diff.renames=false diff --name-only >&2
  exit 1
fi
untracked="$(git ls-files --others --exclude-standard | grep -Ev '^live-platforms/covers/' || true)"
if [ -n "$untracked" ]; then
  echo "Refusing to publish: untracked files outside the cover set exist." >&2
  printf '%s\n' "$untracked" >&2
  exit 1
fi

git -c user.name='github-actions[bot]' \
    -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
    commit -m "Refresh live platform covers (${GITHUB_RUN_ID:-local})"
committed=1

for attempt in 1 2 3; do
  git fetch --quiet origin main

  if ! git -c user.name='github-actions[bot]' -c user.email='41898282+github-actions[bot]@users.noreply.github.com' rebase origin/main; then
    git rebase --abort || true
    echo "Could not rebase onto origin/main; refusing to publish over concurrent work." >&2
    exit 1
  fi

  # Re-check after rebase: this commit may only touch the five known covers and
  # must not contain a symlink entry.
  commit_symlinks="$(git ls-tree -r HEAD -- "$PUBLISH_DIR" | awk '$1 == "120000" { print $4 }')"
  if [ -n "$commit_symlinks" ]; then
    echo "Refusing to publish a commit with symlink entries:" >&2
    printf '%s\n' "$commit_symlinks" >&2
    exit 1
  fi
  commit_paths="$(git -c diff.renames=false show --pretty=format: --name-only HEAD | sed '/^[[:space:]]*$/d')"
  unexpected="$(printf '%s\n' "$commit_paths" | grep -Ev "$ALLOWED_PATH_REGEX" || true)"
  if [ -n "$unexpected" ]; then
    echo "Refusing to publish a commit that touches unexpected paths:" >&2
    printf '%s\n' "$unexpected" >&2
    exit 1
  fi

  if git push --quiet origin HEAD:main; then
    echo "Published $(printf '%s\n' "$staged" | wc -l | tr -d ' ') validated cover files."
    exit 0
  fi

  echo "Push rejected on attempt $attempt; fetching the latest main and retrying." >&2
  sleep $((attempt * 5))
done

echo "Could not publish after 3 attempts; no force push was attempted." >&2
exit 1

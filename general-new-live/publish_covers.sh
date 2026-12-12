#!/usr/bin/env bash
# Commit and publish only the validated general live PNG covers.
#
# Safety model (mirrors live-platforms/publish_covers.sh and
# animation-live/publish_covers.sh):
#   * only runs from main;
#   * refuses local commits that are not already on origin/main;
#   * independently validates the complete 83-file set before staging, with a
#     pixel proof against the pinned originals outside the proved masks when
#     the staged assets are present;
#   * refuses symlinked covers and unexpected files;
#   * stages only general-new-live/covers/ and refuses every other path;
#   * refuses deletions, unexpected staged paths, and a dirty tree;
#   * creates a commit only when cover bytes actually changed;
#   * rebases onto the latest origin/main before each push attempt;
#   * never force-pushes; a conflict aborts and preserves concurrent work.
#
# Optional environment overrides exist only so the test suite can point the
# script at a temporary repository and bare remote.  The workflow uses defaults.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${GENERAL_REPO_ROOT:-$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel)}"
cd "$REPO_ROOT"

PUBLISH_DIR="${GENERAL_PUBLISH_DIR:-general-new-live/covers}"
VALIDATOR="${GENERAL_VALIDATOR:-$SCRIPT_DIR/validate_covers.py}"
ASSETS_DIR="${GENERAL_ASSETS_DIR:-$SCRIPT_DIR/assets}"
ALLOWED_BRANCH="${GENERAL_ALLOWED_BRANCH:-main}"
PYTHON="${GENERAL_PYTHON:-python3}"

case "$PUBLISH_DIR" in
  *[!A-Za-z0-9/_-]*)
    echo "Refusing unsafe publish directory name: $PUBLISH_DIR" >&2
    exit 1
    ;;
esac

# Folder ids are lower-case letters, digits and hyphens; only PNGs may exist.
ALLOWED_PATH_REGEX="^${PUBLISH_DIR}/[a-z0-9-]+\.png$"

branch="$(git symbolic-ref --short -q HEAD || true)"
if [ "$branch" != "$ALLOWED_BRANCH" ]; then
  echo "Refusing to publish from '${branch:-detached HEAD}'; expected $ALLOWED_BRANCH." >&2
  exit 1
fi

# Never publish unrelated local commits that are not already on origin/main.
git fetch --quiet origin "$ALLOWED_BRANCH"
if ! git merge-base --is-ancestor HEAD "origin/$ALLOWED_BRANCH"; then
  echo "Refusing to publish: local $ALLOWED_BRANCH has commits that are not on origin/$ALLOWED_BRANCH." >&2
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

# Independent gate over the exact files that would be committed.  When the
# staged assets are present, require the lossless outside-mask pixel proof.
validator_args=("$PUBLISH_DIR")
if [ -d "$ASSETS_DIR" ]; then
  validator_args+=(--assets "$ASSETS_DIR" --require-pixel-proof)
fi
if ! "$PYTHON" "$VALIDATOR" "${validator_args[@]}"; then
  echo "Refusing to publish: the independent cover validator failed." >&2
  exit 1
fi

# Snapshot the index so a refusal after staging restores it without touching
# the working tree or pre-existing staged changes.
index_path="$(git rev-parse --git-path index)"
index_backup="$(mktemp "${TMPDIR:-/tmp}/general-live-index.XXXXXX")"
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

# No deletions: a refresh must only replace or add expected covers.
deleted="$(git -c diff.renames=false diff --cached --diff-filter=D --name-only -- "$PUBLISH_DIR")"
if [ -n "$deleted" ]; then
  echo "Refusing to publish deletions:" >&2
  printf '%s\n' "$deleted" >&2
  exit 1
fi

# Every staged path must be a JPEG directly inside the cover directory.
staged="$(git -c diff.renames=false diff --cached --name-only -- "$PUBLISH_DIR")"
unexpected="$(printf '%s\n' "$staged" | grep -Ev "$ALLOWED_PATH_REGEX" || true)"
if [ -n "$unexpected" ]; then
  echo "Refusing to publish unexpected paths:" >&2
  printf '%s\n' "$unexpected" >&2
  exit 1
fi

# Nothing outside the cover directory may be staged in this workflow.
outside="$(git -c diff.renames=false diff --cached --name-only | grep -Ev "^${PUBLISH_DIR}/" || true)"
if [ -n "$outside" ]; then
  echo "Refusing to commit because unexpected paths are staged:" >&2
  printf '%s\n' "$outside" >&2
  exit 1
fi

# The rest of the tree must be clean so the later rebase cannot be blocked and
# unrelated work cannot ride along.  Generated evidence is ignored by the
# deployed .gitignore, so it does not count as untracked here.
if ! git -c diff.renames=false diff --quiet; then
  echo "Refusing to publish: tracked files outside the cover set are modified." >&2
  git -c diff.renames=false diff --name-only >&2
  exit 1
fi
untracked="$(git ls-files --others --exclude-standard | grep -Ev "^${PUBLISH_DIR}/" || true)"
if [ -n "$untracked" ]; then
  echo "Refusing to publish: untracked files outside the cover set exist." >&2
  printf '%s\n' "$untracked" >&2
  exit 1
fi

export GIT_COMMITTER_NAME='github-actions[bot]'
export GIT_COMMITTER_EMAIL='41898282+github-actions[bot]@users.noreply.github.com'
git -c user.name='github-actions[bot]' \
    -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
    commit -m "Refresh general live covers (${GITHUB_RUN_ID:-local})"
committed=1

for attempt in 1 2 3; do
  git fetch --quiet origin "$ALLOWED_BRANCH"

  if ! git rebase "origin/$ALLOWED_BRANCH"; then
    git rebase --abort || true
    echo "Could not rebase onto origin/$ALLOWED_BRANCH; refusing to publish over concurrent work." >&2
    exit 1
  fi

  # If another run already published exactly these bytes, the commit is empty
  # after rebase. That is a successful no-op, not a reason to push or fail.
  if [ "$(git rev-list --count "origin/$ALLOWED_BRANCH"..HEAD)" -eq 0 ]; then
    echo "No publishable commit remains after rebase; the change is already on origin."
    exit 0
  fi

  # Re-check after rebase: this commit may only touch cover JPEGs and must not
  # contain a symlink entry.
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

  if git push --quiet origin "HEAD:$ALLOWED_BRANCH"; then
    echo "Published $(printf '%s\n' "$staged" | wc -l | tr -d ' ') validated cover files."
    exit 0
  fi

  echo "Push rejected on attempt $attempt; fetching the latest $ALLOWED_BRANCH and retrying." >&2
  sleep $((attempt * 5))
done

echo "Could not publish after 3 attempts; no force push was attempted." >&2
exit 1

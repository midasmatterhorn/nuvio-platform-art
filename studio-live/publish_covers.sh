#!/usr/bin/env bash
# Commit and publish only the validated studio cover WebPs.
#
# Safety model (mirrors the reviewed publishers in midasmatterhorn/nuvio-platform-art):
#   * only runs from the configured publish branch (publisher.json);
#   * refuses local commits that are not already on origin/<branch>;
#   * independently validates the complete 14-file set before staging;
#   * refuses symlinks, deletions, unexpected staged paths and a dirty tree;
#   * commits only covers/studios/<slug>.webp, with a bot identity;
#   * rebases onto the latest origin/<branch> before each push attempt;
#   * never force-pushes; a conflict aborts and preserves concurrent work.
#
# Environment overrides exist for tests. The workflow uses the defaults.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${COVER_REPO_ROOT:-$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel)}"
cd "$REPO_ROOT"

export GIT_AUTHOR_NAME="${COVER_GIT_NAME:-github-actions[bot]}"
export GIT_AUTHOR_EMAIL="${COVER_GIT_EMAIL:-41898282+github-actions[bot]@users.noreply.github.com}"
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME"
export GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"

PACKAGE_DIR="${COVER_PACKAGE_DIR:-$SCRIPT_DIR}"
PYTHON="${COVER_PYTHON:-python3}"
PUBLISH_DIR="${COVER_PUBLISH_DIR:-$("$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1]))["repo_published_directory"])' "$PACKAGE_DIR/publisher.json")}"
ALLOWED_BRANCH="${COVER_ALLOWED_BRANCH:-$("$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1]))["repo_published_branch"])' "$PACKAGE_DIR/publisher.json")}"
EXPECTED_COUNT="${COVER_EXPECTED_COUNT:-$("$PYTHON" -c 'import json,sys; print(json.load(open(sys.argv[1]))["expected_count"])' "$PACKAGE_DIR/publisher.json")}"
VALIDATOR="${COVER_VALIDATOR:-$PACKAGE_DIR/validate_covers.py}"
COMMIT_MESSAGE="${COVER_COMMIT_MESSAGE:-Refresh studio covers (${GITHUB_RUN_ID:-local})}"

case "$PUBLISH_DIR" in
  *[!A-Za-z0-9/_-]*)
    echo "Refusing unsafe publish directory name: $PUBLISH_DIR" >&2
    exit 1
    ;;
esac

ALLOWED_PATH_REGEX="^${PUBLISH_DIR}/[a-z0-9-]+\.webp$"

branch="$(git symbolic-ref --short -q HEAD || true)"
if [ "$branch" != "$ALLOWED_BRANCH" ]; then
  echo "Refusing to publish from '${branch:-detached HEAD}'; expected $ALLOWED_BRANCH." >&2
  exit 1
fi

git fetch --quiet origin "$ALLOWED_BRANCH"
if ! git merge-base --is-ancestor HEAD "origin/$ALLOWED_BRANCH"; then
  echo "Refusing to publish: local $ALLOWED_BRANCH has commits that are not on origin/$ALLOWED_BRANCH." >&2
  exit 1
fi

if [ ! -d "$PUBLISH_DIR" ]; then
  echo "Refusing to publish: $PUBLISH_DIR is missing." >&2
  exit 1
fi

symlinked_paths="$(find "$PUBLISH_DIR" -type l -print)"
if [ -n "$symlinked_paths" ]; then
  echo "Refusing to publish symlinked cover paths:" >&2
  printf '%s\n' "$symlinked_paths" >&2
  exit 1
fi

tracked_symlinks="$(git ls-files -s -- "$PUBLISH_DIR" | awk '$1 == "120000" { print $4 }')"
if [ -n "$tracked_symlinks" ]; then
  echo "Refusing to publish tracked symlink entries:" >&2
  printf '%s\n' "$tracked_symlinks" >&2
  exit 1
fi

file_count="$(find "$PUBLISH_DIR" -maxdepth 1 -type f -name '*.webp' | wc -l | tr -d ' ')"
if [ "$file_count" -ne "$EXPECTED_COUNT" ]; then
  echo "Refusing to publish: found $file_count WebPs, expected $EXPECTED_COUNT." >&2
  exit 1
fi

validator_args=("$PUBLISH_DIR" --complete)
if [ -n "${COVER_STATUS:-}" ] && [ -f "${COVER_STATUS}" ]; then
  validator_args+=(--status "$COVER_STATUS")
fi
if ! "$PYTHON" "$VALIDATOR" "${validator_args[@]}"; then
  echo "Refusing to publish: the independent cover validator failed." >&2
  exit 1
fi

index_path="$(git rev-parse --git-path index)"
index_backup="$(mktemp "${TMPDIR:-/tmp}/studio-cover-index.XXXXXX")"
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

deleted="$(git -c diff.renames=false diff --cached --diff-filter=D --name-only -- "$PUBLISH_DIR")"
if [ -n "$deleted" ]; then
  echo "Refusing to publish deletions:" >&2
  printf '%s\n' "$deleted" >&2
  exit 1
fi

staged="$(git -c diff.renames=false diff --cached --name-only -- "$PUBLISH_DIR")"
unexpected="$(printf '%s\n' "$staged" | grep -Ev "$ALLOWED_PATH_REGEX" || true)"
if [ -n "$unexpected" ]; then
  echo "Refusing to publish unexpected paths:" >&2
  printf '%s\n' "$unexpected" >&2
  exit 1
fi

outside="$(git -c diff.renames=false diff --cached --name-only | grep -Ev "^${PUBLISH_DIR}/" || true)"
if [ -n "$outside" ]; then
  echo "Refusing to commit because unexpected paths are staged:" >&2
  printf '%s\n' "$outside" >&2
  exit 1
fi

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

git -c user.name="$GIT_AUTHOR_NAME" -c user.email="$GIT_AUTHOR_EMAIL" \
    commit -m "$COMMIT_MESSAGE"
committed=1

for attempt in 1 2 3; do
  git fetch --quiet origin "$ALLOWED_BRANCH"

  if ! git -c user.name="$GIT_AUTHOR_NAME" -c user.email="$GIT_AUTHOR_EMAIL" \
      rebase "origin/$ALLOWED_BRANCH"; then
    git rebase --abort || true
    echo "Could not rebase onto origin/$ALLOWED_BRANCH; refusing to publish over concurrent work." >&2
    exit 1
  fi

  if [ "$(git rev-list --count "origin/$ALLOWED_BRANCH"..HEAD)" -eq 0 ]; then
    echo "No publishable commit remains after rebase; the change is already on origin."
    exit 0
  fi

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

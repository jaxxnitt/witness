#!/bin/bash
# Build the bot benchmark repo: per case, base/head branches for the bug PR and the fix PR.
set -euo pipefail
S=${S:?set S to a scratch folder holding fresh/set and fresh/work}
SET=$S/fresh/set/projects; WORK=$S/fresh/work; B=$S/botbench/repo
CASES="boltons-1 boltons-2 boltons-3 boltons-4 boltons-5 boltons-6 dateutil-1 packaging-1 packaging-2 packaging-3 packaging-5 pygments-1 pygments-2 tomlkit-1 tomlkit-2 tomlkit-3 tomlkit-4 tomlkit-5 tomlkit-6 toolz-1"
rm -rf $B; git init -q -b main $B; cd $B
export GIT_AUTHOR_NAME=bench GIT_AUTHOR_EMAIL=bench@example.com GIT_COMMITTER_NAME=bench GIT_COMMITTER_EMAIL=bench@example.com
export GIT_AUTHOR_DATE="2026-12-16T12:00:00Z" GIT_COMMITTER_DATE="2026-12-16T12:00:00Z"
cat > README.md <<'R'
# review-bench

Pull requests taken from real, already-fixed bugs in public Python projects, used to compare automated code reviewers.
Each case has two PRs: one that changes behaviour in a way that was later reported and fixed upstream, and one that is the upstream fix.
R
cat > .coderabbit.yaml <<'R'
reviews:
  auto_review:
    enabled: true
    base_branches: [".*"]
R
git add . && git commit -qm "review-bench"
for c in $CASES; do
  p=${c%-*}; n=${c##*-}
  src=$WORK/$p
  fixed=$(grep fixed_commit_id $SET/$p/bugs/$n/bug.info | cut -d'"' -f2)
  git fetch -q --no-tags --depth=2 $src $fixed 2>/dev/null || git fetch -q --no-tags $src
  export GIT_INDEX_FILE=$B/.git/idx-$c
  # tree before the fix commit (old tests, buggy code), so the fix's new regression tests are not visible
  git read-tree $fixed^
  git rm -q -r --cached --ignore-unmatch .github/workflows .coderabbit.yaml .cursor >/dev/null
  # keep the bench config so CodeRabbit reviews PRs to any base
  git update-index --add --cacheinfo 100644,$(git rev-parse main:.coderabbit.yaml),.coderabbit.yaml
  tbug=$(git write-tree)
  git apply --cached $SET/$p/bugs/$n/bug_patch.txt
  tfix=$(git write-tree)
  rm -f $GIT_INDEX_FILE; unset GIT_INDEX_FILE
  f=$(git commit-tree $tfix -m "$p snapshot")
  # bug PR: base = fixed code, head = change back to buggy
  b=$(git commit-tree $tbug -p $f -m "Update $p")
  git branch -f $c/bug-base $f; git branch -f $c/bug-head $b
  # fix PR: base = buggy code, head = upstream fix
  bb=$(git commit-tree $tbug -m "$p snapshot")
  ff=$(git commit-tree $tfix -p $bb -m "Update $p")
  git branch -f $c/fix-base $bb; git branch -f $c/fix-head $ff
  echo "$c $(git diff --stat $f $b | tail -1)"
done
git gc -q --prune=now
du -sh .git

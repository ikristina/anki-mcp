#!/usr/bin/env bash
# Package every skill in .claude/skills/ as dist/skills/<name>.skill (a ZIP with <name>/SKILL.md at the top), ready to
# upload in claude.ai under Customize > Skills. The upload drops `allowed-tools`: its mcp__anki__* names only match
# Claude Code's server name, and claude.ai shows the server under the connector's own name.
set -euo pipefail
cd "$(dirname "$0")/.."
out=dist/skills
rm -rf "$out" && mkdir -p "$out"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for dir in .claude/skills/*/; do
  name=$(basename "$dir")
  cp -R "$dir" "$tmp/$name"
  sed -i.bak '/^allowed-tools:/d' "$tmp/$name/SKILL.md" && rm "$tmp/$name/SKILL.md.bak"
  desc=$(sed -n 's/^description: //p' "$tmp/$name/SKILL.md")
  if [ "${#desc}" -gt 200 ]; then echo "$name: description is ${#desc} chars, claude.ai allows 200" >&2; exit 1; fi
  case "$desc" in *[\<\>]*) echo "$name: description has angle brackets, which claude.ai refuses" >&2; exit 1;; esac
  (cd "$tmp" && zip -qr "$OLDPWD/$out/$name.skill" "$name")
  echo "$out/$name.skill"
done

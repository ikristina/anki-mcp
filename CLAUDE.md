@AGENTS.md

## Claude Code specifics

- Skills in `.claude/skills/` are part of the product. Keep their field names and deck conventions in sync with the server.
- Skill descriptions stay at 200 characters or less, with no angle brackets (claude.ai's rules). `scripts/package_skills.sh` builds upload-ready `.skill` files in `dist/skills/` and fails on a longer description.
- `language-cards` runs on `model: haiku` to keep vocab entry cheap; don't raise it without asking.

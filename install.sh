#!/usr/bin/env bash
# Instalace skillu fresh-session + hooků pro Claude Code.
#
#   ./install.sh --user                 do ~/.claude (lokální Claude Code, všechny projekty)
#   ./install.sh --project /cesta/repo  do <repo>/.claude (commitni → funguje i v cloudu)
#   ./install.sh --user --uninstall     odinstalace (stejně pro --project)
#   ./install.sh ... --skill-only       jen skill, bez hooků (bez automatické detekce)
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
scope="" target="" uninstall=0 skill_only=0
while [ $# -gt 0 ]; do
  case "$1" in
    --user) scope=user; target="${CLAUDE_CONFIG_DIR:-$HOME/.claude}" ;;
    --project) scope=project; target="$(cd "${2:?chybí cesta k repozitáři}" && pwd)/.claude"; shift ;;
    --uninstall) uninstall=1 ;;
    --skill-only) skill_only=1 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "Neznámý parametr: $1" >&2; exit 2 ;;
  esac
  shift
done
[ -n "$scope" ] || { sed -n '2,9p' "$0"; exit 2; }
command -v python3 >/dev/null || { echo "Chybí python3." >&2; exit 1; }

if [ "$scope" = user ]; then
  hook_cmd='python3 "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills/fresh-session/scripts/context_hook.py"'
else
  hook_cmd='python3 "$CLAUDE_PROJECT_DIR/.claude/skills/fresh-session/scripts/context_hook.py"'
fi

mkdir -p "$target/skills"
if [ "$uninstall" = 1 ]; then
  rm -rf "$target/skills/fresh-session"
else
  rm -rf "$target/skills/fresh-session"
  cp -R "$here/skill/fresh-session" "$target/skills/fresh-session"
  chmod +x "$target/skills/fresh-session/scripts/context_hook.py"
fi

# Sloučení hooků do settings.json (ostatní nastavení zůstane, záloha *.bak)
[ "$skill_only" = 1 ] && [ "$uninstall" = 0 ] && { echo "Skill nainstalován do $target/skills/fresh-session (bez hooků)."; exit 0; }
python3 - "$target/settings.json" "$hook_cmd" "$uninstall" <<'PY'
import json, shutil, sys
from pathlib import Path
path, cmd, uninstall = Path(sys.argv[1]), sys.argv[2], sys.argv[3] == "1"
MARK = "fresh-session/scripts/context_hook.py"
data = {}
if path.exists():
    try:
        data = json.loads(path.read_text() or "{}")
    except ValueError as e:
        sys.exit(f"{path} není platný JSON ({e}) – oprav ho a spusť znovu.")
    shutil.copy(path, str(path) + ".bak")
hooks = data.setdefault("hooks", {})
for event in list(hooks):                     # odstranit staré záznamy fresh-session
    groups = []
    for g in hooks[event]:
        g["hooks"] = [h for h in g.get("hooks", []) if MARK not in h.get("command", "")]
        if g["hooks"]:
            groups.append(g)
    if groups:
        hooks[event] = groups
    else:
        del hooks[event]
if not uninstall:
    entry = {"type": "command", "command": cmd, "timeout": 15}
    for event in ("SessionStart", "UserPromptSubmit", "Stop"):
        hooks.setdefault(event, []).append({"hooks": [dict(entry)]})
    hooks.setdefault("PostToolUse", []).append({"matcher": "*", "hooks": [dict(entry)]})
if not hooks:
    data.pop("hooks")
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
PY

if [ "$uninstall" = 1 ]; then
  echo "fresh-session odinstalován z $target."
else
  echo "fresh-session nainstalován do $target (skill + hooky v settings.json)."
  [ "$scope" = project ] && echo "Commitni složku .claude/ (skills/fresh-session a settings.json), aby to fungovalo i v cloudových relacích."
  echo "Restartuj Claude Code (nebo otevři novou relaci), aby se hooky načetly."
fi

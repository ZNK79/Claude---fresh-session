#!/usr/bin/env python3
"""fresh-session – hlídač degradace kontextu pro Claude Code.

Jako hook (JSON na stdin, událost podle `hook_event_name`):
  SessionStart      po kompresi kontextu upozorní; v nové relaci načte čekající předávku
  UserPromptSubmit  nad prahem přidá modelu poznámku k nové zprávě uživatele
  PostToolUse       během dlouhé práce připomene předávku; hlídá sérii selhání nástrojů
  Stop              nad prahem jednou zastaví konec tahu a nechá model práci předat

Ručně:
  context_hook.py status   [--transcript CESTA]  stav kontextu aktuální relace
  context_hook.py prepare  [--transcript CESTA]  archivuje starou předávku, založí kostru nové
  context_hook.py repo-url                        https adresa repozitáře (z git remote origin)
  context_hook.py spawn                           lokálně otevře novou relaci (tmux / macOS)

Nastavení (proměnné prostředí, např. v bloku "env" v settings.json):
  FRESH_SESSION_WARN=60000        růst kontextu v tokenech -> jednorázové upozornění
  FRESH_SESSION_HANDOFF=100000    růst kontextu -> předat práci nové relaci
  FRESH_SESSION_MAX_TOTAL=160000  celková velikost kontextu -> předat vždy
  FRESH_SESSION_ERROR_STREAK=4    tolik selhání nástrojů za sebou = „točí se v kruhu“
  FRESH_SESSION_AUTO=1            0 = jen radit, nikdy nezastavovat konec tahu
  FRESH_SESSION_SPAWN=auto        auto | tmux | macos | none (jak otevřít lokální relaci)
  FRESH_SESSION_DISABLE=1         úplně vypnout
"""

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HEADER_MARK = "<!-- fresh-session:handoff -->"
SKILL_DIR = Path(__file__).resolve().parent.parent
TAG = "[fresh-session]"


# ---------------------------------------------------------------- nastavení

def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


class Cfg:
    warn = env_int("FRESH_SESSION_WARN", 60_000)
    handoff = env_int("FRESH_SESSION_HANDOFF", 100_000)
    max_total = env_int("FRESH_SESSION_MAX_TOTAL", 160_000)
    error_streak = env_int("FRESH_SESSION_ERROR_STREAK", 4)
    auto = os.environ.get("FRESH_SESSION_AUTO", "1") != "0"
    spawn = os.environ.get("FRESH_SESSION_SPAWN", "auto")
    max_age_h = env_int("FRESH_SESSION_MAX_AGE_H", 24)
    renudge_every = 25_000      # PostToolUse: znovu připomenout po dalších N tokenech
    reblock_every = 40_000      # Stop: znovu zastavit po dalších N tokenech


def config_dir():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def state_path(session_id):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id or "unknown")
    return config_dir() / "fresh-session" / "state" / f"{safe}.json"


def project_dir(payload=None):
    p = os.environ.get("CLAUDE_PROJECT_DIR") or (payload or {}).get("cwd") or os.getcwd()
    return Path(p)


def handoff_path(project):
    return Path(project) / ".claude" / "handoff" / "HANDOFF.md"


def is_cloud():
    return os.environ.get("CLAUDE_CODE_REMOTE", "").lower() == "true"


def fmt(n):
    return f"{n:,}".replace(",", " ")


# ---------------------------------------------------------------- čtení transcriptu

def new_state():
    return {"offset": 0, "baseline": None, "total": 0, "compactions": 0,
            "error_streak": 0, "warned": False, "last_nudge_total": 0,
            "stop_blocks": 0, "last_stop_block_total": 0, "struggle_active": False}


def scan(transcript, st=None):
    """Inkrementálně načte transcript (JSONL) od posledního offsetu.

    total    = vstupní tokeny posledního volání modelu v hlavní větvi
               (input + cache_creation + cache_read) = velikost kontextu
    baseline = totéž u prvního volání (systémový prompt, nástroje, první zpráva)
    """
    st = {**new_state(), **(st or {})}
    try:
        size = transcript.stat().st_size
    except OSError:
        return st
    if size < st["offset"]:          # soubor přepsán -> začni znovu
        st = new_state()
    with open(transcript, "rb") as f:
        f.seek(st["offset"])
        data = f.read()
    end = data.rfind(b"\n")
    if end < 0:
        return st
    st["offset"] += end + 1
    for raw in data[: end + 1].splitlines():
        if (b'"usage"' not in raw and b"tool_result" not in raw
                and b"compact_boundary" not in raw):
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get("isSidechain"):
            continue
        kind = d.get("type")
        if kind == "system" and d.get("subtype") == "compact_boundary":
            st["compactions"] += 1
            continue
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        if kind == "assistant":
            if msg.get("model") == "<synthetic>":
                continue
            u = msg.get("usage") or {}
            ctx = sum(int(u.get(k) or 0) for k in
                      ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            if ctx <= 0:
                continue
            if st["baseline"] is None:
                st["baseline"] = ctx
            st["total"] = ctx
        elif kind == "user" and isinstance(msg.get("content"), list):
            for c in msg["content"]:
                if isinstance(c, dict) and c.get("type") == "tool_result":
                    if c.get("is_error"):
                        st["error_streak"] += 1
                    else:
                        st["error_streak"] = 0
                        st["struggle_active"] = False
    return st


def metrics(st):
    total = st["total"]
    growth = max(0, total - (st["baseline"] or total))
    if growth >= Cfg.handoff or total >= Cfg.max_total or st["compactions"] > 0:
        level = "handoff"
    elif growth >= Cfg.warn:
        level = "warn"
    else:
        level = "ok"
    return total, growth, level


def describe(st):
    total, growth, _ = metrics(st)
    s = f"kontext ~{fmt(total)} tokenů (+{fmt(growth)} od začátku relace"
    if st["compactions"]:
        s += f", {st['compactions']}× komprese"
    return s + ")"


# ---------------------------------------------------------------- předávka (HANDOFF.md)

def read_header(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None, ""
    if not text.startswith(HEADER_MARK):
        return None, text
    head = {}
    for line in text.splitlines()[1:40]:
        if line.strip() == "---":
            break
        if ":" in line:
            k, v = line.split(":", 1)
            head[k.strip()] = v.strip()
    return head, text


def handed_off(project, session_id):
    head, _ = read_header(handoff_path(project))
    return bool(head) and head.get("from_session") == session_id


def mark_consumed(path, text, session_id):
    now = dt.datetime.now().isoformat(timespec="seconds")
    new = re.sub(r"(?m)^status: *pending *$",
                 f"status: consumed\nconsumed_by: {session_id}\nconsumed_at: {now}", text, count=1)
    try:
        Path(path).write_text(new, encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------- hook

def emit(event, text):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}},
                     ensure_ascii=False))


def load_state(sid):
    try:
        return json.loads(state_path(sid).read_text())
    except (OSError, ValueError):
        return None


def save_state(sid, st):
    p = state_path(sid)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(st))
        tmp.replace(p)
    except OSError:
        pass


def on_session_start(payload, sid, st):
    source = payload.get("source", "")
    project = project_dir(payload)
    if source == "compact":
        st["compactions"] = max(st["compactions"], 1)
        emit("SessionStart",
             f"{TAG} Právě proběhla komprese kontextu: podrobnosti z dřívějška se ztratily "
             "a shrnutí může být nepřesné. Dokonči rozdělaný krok a pak spusť skill "
             "`fresh-session` (předávka ověřená proti stavu repozitáře + nová relace). "
             "Pokud je zbývající práce triviální, stačí ji dokončit.")
        return
    if source not in ("startup", "clear"):
        return
    path = handoff_path(project)
    head, text = read_header(path)
    if not head or head.get("status") != "pending" or head.get("from_session") == sid:
        return
    try:
        age_h = (dt.datetime.now().timestamp() - path.stat().st_mtime) / 3600
    except OSError:
        return
    if age_h > Cfg.max_age_h:
        emit("SessionStart",
             f"{TAG} V {path} leží nevyužitá předávka stará {age_h:.0f} h. "
             "Nenačítej ji automaticky; jen se uživatele zeptej, jestli na ni chce navázat.")
        return
    body = text if len(text) <= 9000 else text[:9000] + "\n…(zkráceno – zbytek přečti v souboru)"
    emit("SessionStart",
         f"{TAG} Tato relace navazuje na předchozí, která skončila kvůli dlouhému kontextu. "
         f"Předávka ({path}):\n\n{body}\n\n"
         "Postup: nejdřív krátce ověř skutečný stav (git status/log, případně rychlé testy), "
         "pak pokračuj prvním bodem v části „Další kroky“. Uživateli jednou větou řekni, "
         "na co navazuješ. Pokud předávka odporuje stavu repozitáře, věř repozitáři.")
    mark_consumed(path, text, sid)


def on_user_prompt(payload, sid, st, handed):
    total, growth, level = metrics(st)
    if handed:
        return
    if level == "handoff":
        emit("UserPromptSubmit",
             f"{TAG} Pozor: {describe(st)}. V takto dlouhém kontextu klesá přesnost. "
             "Je-li nový požadavek malý (otázka, drobná úprava), vyřiď ho a potom spusť skill "
             "`fresh-session`. Jde-li o novou nebo větší práci, spusť `fresh-session` hned "
             "a tento požadavek zapiš do předávky jako první další krok.")
    elif level == "warn" and not st["warned"]:
        st["warned"] = True
        emit("UserPromptSubmit",
             f"{TAG} Informace: {describe(st)}. Zatím v pořádku, ale nezačínej v této relaci "
             "rozsáhlé nové téma; při přechodu na nový úkol nabídni `fresh-session`.")


def on_post_tool(payload, sid, st, handed):
    total, growth, level = metrics(st)
    notes = []
    if not handed and level == "handoff" and (
            st["last_nudge_total"] == 0 or total - st["last_nudge_total"] >= Cfg.renudge_every):
        st["last_nudge_total"] = total
        notes.append(f"{describe(st)} – přes práh. Dokonči právě rozdělanou změnu tak, aby kód "
                     "nezůstal rozbitý, nezačínej nic dalšího a spusť skill `fresh-session`.")
    if st["error_streak"] >= Cfg.error_streak and not st["struggle_active"]:
        st["struggle_active"] = True
        notes.append(f"Posledních {st['error_streak']} volání nástrojů za sebou selhalo. Neopakuj "
                     "stejný postup: zastav se, sepiš hypotézy a co už nefungovalo. Pokud je "
                     "kontext dlouhý, je to dobrá chvíle pro `fresh-session`.")
    if notes:
        emit("PostToolUse", f"{TAG} " + " ".join(notes))


def on_stop(payload, sid, st, handed):
    if payload.get("stop_hook_active") or handed or not Cfg.auto:
        return
    total, growth, level = metrics(st)
    if level != "handoff":
        return
    if st["stop_blocks"] and total - st["last_stop_block_total"] < Cfg.reblock_every:
        return
    st["stop_blocks"] += 1
    st["last_stop_block_total"] = total
    print(json.dumps({"decision": "block", "reason":
          f"{TAG} {describe(st)} – přes práh pro novou relaci. Pokud zbývá jakákoli práce "
          "(nebo uživatel čeká na pokračování), spusť teď skill `fresh-session`: sepiš předávku "
          "a založ novou relaci. Pokud je vše hotové a nic nezbývá, napiš uživateli jen jednu "
          "větu, že další úkol je lepší začít v nové relaci (/fresh-session), a skonči."},
          ensure_ascii=False))


def run_hook():
    if os.environ.get("FRESH_SESSION_DISABLE") == "1":
        return
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return
    if payload.get("agent_id"):          # hook ze subagenta – neřešíme
        return
    event = payload.get("hook_event_name", "")
    sid = payload.get("session_id") or ""
    tp = payload.get("transcript_path")
    st = load_state(sid) or new_state()
    if tp and Path(tp).exists():
        st = scan(Path(tp), st)
    if event == "SessionStart":
        on_session_start(payload, sid, st)
    else:
        handed = handed_off(project_dir(payload), sid)
        {"UserPromptSubmit": on_user_prompt, "PostToolUse": on_post_tool,
         "Stop": on_stop}.get(event, lambda *a: None)(payload, sid, st, handed)
    save_state(sid, st)


# ---------------------------------------------------------------- ruční příkazy

def find_transcript(project):
    base = config_dir() / "projects"
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if sid:
        hits = list(base.glob(f"*/{sid}.jsonl"))
        if hits:
            return hits[0]
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(project))
    cands = list((base / slug).glob("*.jsonl")) or list(base.glob("*/*.jsonl"))
    return max(cands, key=lambda p: p.stat().st_mtime) if cands else None


def git(*args, cwd=None):
    try:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                              timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def arg_transcript(argv, project):
    if "--transcript" in argv:
        i = argv.index("--transcript")
        if i + 1 < len(argv):
            return Path(argv[i + 1])
    return find_transcript(project)


def cmd_status(argv):
    project = project_dir()
    tp = arg_transcript(argv, project)
    if not tp or not tp.exists():
        print("transcript: nenalezen (použij --transcript CESTA)")
        return 1
    st = scan(tp)
    total, growth, level = metrics(st)
    print(f"session_id: {tp.stem}")
    print(f"transcript: {tp}")
    print(f"environment: {'cloud' if is_cloud() else 'local'}")
    print(f"context_total: {fmt(total)} tokenů (vstup posledního volání modelu)")
    print(f"baseline: {fmt(st['baseline'] or 0)} (systém, nástroje, první zpráva)")
    print(f"conversation_growth: {fmt(growth)}")
    print(f"compactions: {st['compactions']}")
    print(f"tool_error_streak: {st['error_streak']}")
    print(f"level: {level}  (prahy: warn +{fmt(Cfg.warn)}, handoff +{fmt(Cfg.handoff)}, "
          f"max {fmt(Cfg.max_total)})")
    print(f"handoff_path: {handoff_path(project)}")
    return 0


def cmd_prepare(argv):
    project = project_dir()
    tp = arg_transcript(argv, project)
    st = scan(tp) if tp and tp.exists() else new_state()
    path = handoff_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        arch = path.parent / "archive"
        arch.mkdir(exist_ok=True)
        stamp = dt.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y%m%d-%H%M%S")
        shutil.move(str(path), str(arch / f"HANDOFF-{stamp}.md"))
    ignore = path.parent / ".gitignore"          # předávky do gitu nepatří
    if not ignore.exists():
        ignore.write_text("*\n")
    template = (SKILL_DIR / "templates" / "HANDOFF.md").read_text(encoding="utf-8")
    header = "\n".join([
        HEADER_MARK,
        "status: draft",
        f"from_session: {tp.stem if tp else 'unknown'}",
        f"created: {dt.datetime.now().isoformat(timespec='seconds')}",
        f"project: {project}",
        f"branch: {git('branch', '--show-current', cwd=project) or '-'}",
        f"context_tokens: {st['total']}",
        "---",
    ])
    path.write_text(header + "\n" + template, encoding="utf-8")
    print(f"handoff_path: {path}")
    print(f"session_id: {tp.stem if tp else 'unknown'}")
    print(f"environment: {'cloud' if is_cloud() else 'local'}")
    return 0


def cmd_repo_url(argv):
    url = git("remote", "get-url", "origin", cwd=project_dir())
    m = re.search(r"([^/:]+)/([^/]+?)(?:\.git)?/?$", url)
    if not m:
        print("")
        return 1
    print(f"https://github.com/{m.group(1)}/{m.group(2)}")
    return 0


def cmd_spawn(argv):
    """Otevře novou interaktivní relaci Claude Code v novém okně terminálu.

    Návratový kód: 0 = otevřeno, 3 = tady to nejde (uživatel má napsat /clear).
    """
    project = str(project_dir())
    claude = shutil.which("claude")
    prompt = ("Navazuješ na předchozí relaci. Přečti předávku v .claude/handoff/HANDOFF.md, "
              "ověř skutečný stav repozitáře a pokračuj prvním bodem v části „Další kroky“.")
    mode = Cfg.spawn
    if is_cloud():
        print("spawn: jsi v cloudu – novou relaci založ nástrojem create_session (viz SKILL.md)")
        return 3
    if not claude or mode == "none":
        print("spawn: nedostupné – uživatel má napsat /clear (předávku načte SessionStart hook)")
        return 3
    try:
        if mode in ("auto", "tmux") and os.environ.get("TMUX") and shutil.which("tmux"):
            subprocess.run(["tmux", "new-window", "-c", project, "-n", "fresh-session",
                            claude, prompt], check=True, timeout=10)
            print("spawn: tmux – nové okno 'fresh-session'")
            return 0
        if mode in ("auto", "macos") and sys.platform == "darwin" and shutil.which("osascript"):
            cmdline = '"cd " & quoted form of (item 1 of argv) & " && " & ' \
                      'quoted form of (item 2 of argv) & " " & quoted form of (item 3 of argv)'
            if os.environ.get("TERM_PROGRAM") == "iTerm.app":
                script = ["on run argv", 'tell application "iTerm"', "activate",
                          "set w to (create window with default profile)",
                          f"tell current session of w to write text ({cmdline})",
                          "end tell", "end run"]
                where = "iTerm – nové okno"
            else:
                script = ["on run argv", 'tell application "Terminal"', "activate",
                          f"do script ({cmdline})", "end tell", "end run"]
                where = "Terminal – nové okno"
            args = ["osascript"]
            for line in script:
                args += ["-e", line]
            subprocess.run(args + [project, claude, prompt], check=True, timeout=20)
            print(f"spawn: {where}")
            return 0
    except (OSError, subprocess.SubprocessError) as e:
        print(f"spawn: selhalo ({e}) – uživatel má napsat /clear")
        return 3
    print("spawn: není tmux ani macOS – uživatel má napsat /clear "
          "(předávku načte SessionStart hook) nebo spustit nové `claude` ve stejné složce")
    return 3


def main():
    argv = sys.argv[1:]
    cmds = {"status": cmd_status, "prepare": cmd_prepare,
            "repo-url": cmd_repo_url, "spawn": cmd_spawn}
    if argv and argv[0] in cmds:
        sys.exit(cmds[argv[0]](argv[1:]))
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__)
        return
    try:
        run_hook()
    except Exception as e:        # hook nesmí nikdy shodit relaci
        print(f"fresh-session hook error: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()

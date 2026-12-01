# fresh-session

Skill pro Claude Code, který **sám pozná, že se kontext relace degraduje**, sepíše přesnou
předávku a **založí novou, čistou relaci**, která v práci pokračuje.

## Jak to funguje

```
 hooky (každý tah / nástroj)          skill fresh-session                 nová relace
 ─────────────────────────────        ─────────────────────────────       ─────────────────────
 čtou skutečné tokeny z transcriptu → 1. dokončí rozdělaný krok        →  cloud: create_session
 + kompresi + série chyb nástrojů     2. ověří stav (git, testy)          lokálně: nové okno
 a nad prahem modelu řeknou           3. napíše .claude/handoff/          (tmux / Terminal / iTerm)
 „spusť fresh-session“                   HANDOFF.md                       jinak: /clear → hook
                                      4. založí novou relaci              předávku načte sám
```

**Signály degradace** (měří se, neodhadují):

| Signál | Výchozí práh | Co se stane |
|---|---|---|
| Růst kontextu od začátku relace | +60 000 tokenů | jednorázové upozornění modelu |
| Růst kontextu | +100 000 tokenů | model má práci předat |
| Celková velikost kontextu | 160 000 tokenů | model má práci předat |
| Proběhla automatická komprese | 1× | model má práci předat |
| Selhání nástrojů za sebou | 4× | „zastav se, netoč se v kruhu“ |

Měří se *růst*, ne jen celek, protože systémový prompt a nástroje mají v každé relaci
pevnou velikost (v cloudu i ~90 000 tokenů) a nová relace by ji měla stejně.

Při překročení prahu hook:
- připomene předávku během práce (`PostToolUse`, nejvýš jednou za +25 000 tokenů),
- na konci tahu **jednou zastaví ukončení** (`Stop`) a nechá model předávku udělat –
  pokud je vše hotové, model jen doporučí novou relaci,
- u nové zprávy uživatele poradí: malá věc → vyřídit a předat, větší → předat hned.

Model navíc skill spustí sám, když pozná příznaky (točí se v kruhu, zapomíná rozhodnutí,
opakovaně ho opravuješ) nebo když napíšeš `/fresh-session` či „nová relace“.

### Co znamená „nová relace“

| Kde | Jak vznikne |
|---|---|
| **Claude Code na webu / v aplikaci (cloud)** | Plně automaticky: commit + push na pracovní větev, `create_session` s předávkou v promptu. Dostaneš odkaz na novou relaci. |
| **Lokálně v tmux** | Plně automaticky: nové okno tmux s `claude`, které hned pokračuje. |
| **Lokálně na macOS** (Terminal / iTerm) | Plně automaticky: nové okno terminálu. |
| **Jinde lokálně** (Windows, Linux bez tmux) | Napíšeš `/clear` a pak „pokračuj“ – hook předávku do nové relace vloží sám. |

Claude nemůže sám napsat vestavěný příkaz `/clear`, proto je tam, kde nejde otevřít nové
okno, potřeba tenhle jeden úkon.

## Instalace

Potřebuješ `python3`.

```bash
git clone https://github.com/ZNK79/claude---fresh-session
```
```bash
cd claude---fresh-session
```

**Lokální Claude Code, všechny projekty:**
```bash
./install.sh --user
```

**Do repozitáře (potřeba pro cloudové relace – ty vidí jen to, co je v repu):**
```bash
./install.sh --project /cesta/k/repu
```
Pak commitni `.claude/skills/fresh-session/` a `.claude/settings.json`.

**Jen skill bez automatické detekce:** přidej `--skill-only`. Složku `skill/fresh-session`
jde zabalit do ZIPu a nahrát i jako vlastní skill na claude.ai.

**Odinstalace:** stejný příkaz s `--uninstall`. Instalátor nemění ostatní nastavení ani cizí
hooky a dělá zálohu `settings.json.bak`.

Po instalaci restartuj Claude Code (hooky se načítají při startu relace).

## Nastavení

V `settings.json` (uživatelském nebo projektovém):

```json
{
  "env": {
    "FRESH_SESSION_WARN": "60000",
    "FRESH_SESSION_HANDOFF": "100000",
    "FRESH_SESSION_MAX_TOTAL": "160000",
    "FRESH_SESSION_ERROR_STREAK": "4",
    "FRESH_SESSION_AUTO": "1",
    "FRESH_SESSION_SPAWN": "auto"
  }
}
```

- `FRESH_SESSION_AUTO=0` – jen radí, nikdy nezastaví konec tahu.
- `FRESH_SESSION_SPAWN` – `auto` | `tmux` | `macos` | `none` (`none` = vždy přes `/clear`).
- `FRESH_SESSION_DISABLE=1` – úplně vypnout.

## Ruční použití

- `/fresh-session` – předat práci hned.
- Stav kontextu aktuální relace:
  ```bash
  python3 ~/.claude/skills/fresh-session/scripts/context_hook.py status
  ```

## Soubory

```
skill/fresh-session/SKILL.md                 postup pro model (předávka + nová relace)
skill/fresh-session/scripts/context_hook.py  hooky + příkazy status / prepare / repo-url / spawn
skill/fresh-session/templates/HANDOFF.md     šablona předávky
install.sh                                   instalace / odinstalace
```

Předávky leží v `<projekt>/.claude/handoff/` (staré v `archive/`) a git je ignoruje.

## Omezení

- Velikost kontextu = vstupní tokeny posledního volání modelu z transcriptu. Je to přesné
  číslo z API, ale až po prvním volání v tahu; kontext subagentů se nepočítá (mají vlastní).
- Větev pro macOS (Terminal/iTerm) je napsaná podle dokumentace AppleScriptu, ale
  neotestovaná na skutečném Macu; tmux, `/clear` a hooky jsou otestované.
- Ve Windows se nové okno neotevírá – používá se `/clear`.

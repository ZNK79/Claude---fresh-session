---
name: fresh-session
description: Předá rozdělanou práci čerstvé relaci Claude Code, když se kontext degraduje. Napíše strukturovanou předávku (HANDOFF.md) ověřenou proti stavu repozitáře a sám založí novou relaci (v cloudu přes create_session, lokálně nové okno tmux/macOS, jinak přes /clear). Použij, když o to požádá hook značkou [fresh-session]; když uživatel řekne „nová session/relace“, „začni načisto“, „kontext je plný“, „fresh session“, „hand off“, /fresh-session; nebo když sám poznáš degradaci – točíš se v kruhu (stejná oprava 2× bez úspěchu), zapomínáš dřívější rozhodnutí, znovu čteš tytéž soubory, uživatel tě opakovaně opravuje, nebo proběhla komprese kontextu uprostřed složitého úkolu. Nepoužívej u krátkých relací, u čistých dotazů, když je úkol těsně před dokončením (dokonči ho), ani když běžíš jako subagent.
---

# fresh-session – předání práce nové relaci

Dlouhý kontext zhoršuje přesnost: model přehlíží dřívější instrukce, opakuje slepé uličky
a „halucinuje“ stav kódu. Lékem je nová relace s krátkou, přesnou předávkou.
Tvůj úkol: **zachránit veškerou podstatnou znalost do předávky a práci přesunout.**

`<SKILL_DIR>` níže = „Base directory for this skill“, kterou vidíš při načtení skillu.

## Postup

### 1. Zastav se na bezpečném místě
Dokonči jen právě rozdělanou atomickou změnu, aby kód nezůstal rozbitý. Nic nového nezačínej.

### 2. Změř a připrav soubor
```bash
python3 <SKILL_DIR>/scripts/context_hook.py prepare
```
Vypíše `handoff_path`, `session_id` a `environment` (cloud/local). Archivuje starou předávku
a založí kostru nové. Hlavičku nad řádkem `---` **neměň** (kromě `status`, viz krok 4).

### 3. Zjisti stav z reality, ne z paměti
Tvůj kontext je právě ten, kterému se nedá věřit. Fakta ověř:
- `git status`, `git diff --stat`, `git log --oneline -10`
- rychlé testy / build, pokud trvají do ~1 minuty (výsledek zapiš)
- otevři klíčové soubory a ověř čísla řádků, která uvádíš

### 4. Napiš předávku
Přečti kostru (`handoff_path`) a přepiš ji vyplněnou, česky, max ~150 řádků. Pravidla:
- **Konkrétně:** `soubor:řádek`, přesné názvy funkcí, příkazy, chybové hlášky. Žádné „opravit tu chybu“.
- **Rozhodnutí s důvodem** a **slepé uličky** jsou nejcennější část – bez nich nová relace
  zopakuje tvé chyby.
- Zapiš všechny požadavky a preference, které uživatel v relaci vyslovil.
- Pokud hook přinesl novou zprávu uživatele, kterou jsi nevyřídil, dej ji jako krok 1.
- Nekopíruj velké bloky kódu – odkaž na soubor.
- Nakonec změň v hlavičce `status: draft` na `status: pending`.

Kontrola: *Dokázal by zkušený vývojář bez jakéhokoli dalšího kontextu pokračovat jen podle
tohoto souboru a repozitáře?* Pokud ne, doplň.

### 5. Založ novou relaci

**Cloud (`environment: cloud`, máš nástroj `create_session` serveru claude-code-remote;
pokud není načtený, najdi ho přes ToolSearch „create_session“):**
1. Práci commitni a pushni na aktuální pracovní větev (nikdy ne na výchozí `main`/`master`;
   pokud jsi na ní, založ větev `fresh-session/<tema>`). Nová relace dostane čerstvý klon –
   co není pushnuté, ztratí se. Předávku (`.claude/handoff/`) necommituj.
2. Zavolej `create_session` s:
   - `source_url`: výstup `python3 <SKILL_DIR>/scripts/context_hook.py repo-url`
     (bez repozitáře parametr vynech)
   - `source_revision` a `outcome_branch`: aktuální větev
   - `title`: „Pokračování: <název úkolu>“
   - `prompt`: úvodní věta *„Navazuješ na předchozí relaci, která skončila kvůli dlouhému
     kontextu. Repozitář je na větvi <větev>. Nejdřív ověř stav (git log/status, rychlé
     testy), pak pokračuj prvním bodem z „Další kroky“. Uživatel komunikuje česky.“*
     a pod ní **celý text předávky** (nová relace soubor neuvidí).
3. Uživateli dej odkaz `https://claude.ai/code/<session_id>` z výsledku.

**Lokálně (`environment: local`):**
```bash
python3 <SKILL_DIR>/scripts/context_hook.py spawn
```
- Kód 0: nová relace se otevřela v novém okně (tmux / Terminal / iTerm) a sama začne pracovat.
  Řekni uživateli, ať staré okno zavře.
- Kód 3: okno otevřít nejde. Řekni uživateli, ať napíše **`/clear`** a pak třeba „pokračuj“ –
  hook předávku do nové relace načte sám. (Bez nainstalovaných hooků: po `/clear` napsat
  „pokračuj podle .claude/handoff/HANDOFF.md“.)

### 6. Ukonči starou relaci
Uživateli napiš 2–3 věty: proč (čísla z kroku 2 nebo pozorované příznaky), kde je předávka,
co se stalo / co má udělat. Pak v této relaci **už nic dalšího nedělej**.

## Když tě sem poslal hook
Zprávy se značkou `[fresh-session]` posílá hook, který čte skutečnou spotřebu tokenů
z transcriptu. Ber je vážně, ale s úsudkem: chybí-li do konce úkolu pár minut práce,
dokonči ho a předávku napiš až potom.

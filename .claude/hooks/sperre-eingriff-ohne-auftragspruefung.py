#!/usr/bin/env python3
"""PreToolUse (Bash, PowerShell; Codex exec): sperrt einen Eingriff ohne gültige Auftragsprüfung.

ADR-2026-12-15-224158 im Repo claudecode, Abschnitt 4 (Paket 1: 4.2 bis 4.6). Jürgen hat „sperren“ entschieden:
Vor jedem Eingriff mit Wirkung auf den Betrieb, vor Git-Historie und Löschen urteilt ein unabhängiger
Auftragsprüfer; Inspektor und Codex prüfen die Ausführung; erst die daraus entstandene Bindung lässt genau diesen
Befehl durch. Dauerfreigabe, Jürgens Ja im Chat und ein Sprachbeleg ersetzen das nicht.

**Freigabeweg (4.2).** `sprachzugang-freigabe.py aktion` und `freigabe_auftrag.py aktion` werden abgelehnt, wenn
der Wortlaut mit `Art: Betriebseingriff`, `Art: Git-Historie`, `Art: Löschen` oder ohne `Art:`-Zeile beginnt und
nicht `.auftragspruefung/<kennung>/wortlaut.txt` eines gültigen Vorgangs ist; `Art: Überstimmung` verlangt
`wortlaut-ueberstimmung.txt` byte-gleich der Neuerzeugung. `Art: Text an Dritte`, `Zahlung`, `Vertrag`, `PR` und
`Formular` gehen durch, wenn weder die Erkennung noch ein Stichwort (`push --force`, `reset --hard`, `Remove-Item`,
`rm -rf`, `DROP`, `TRUNCATE`) anschlägt.

**Eingriff am Befehl (4.3, 4.4).** Liegt `.claude/hooks/lade-pruefregel-betriebseingriff.py` im Repo, erkennt
dessen `erkenne` unverändert; sonst die Grunderkennung der Bibliothek. In jedem Repo zusätzlich Git-Historie und
rekursives Löschen. Ein erkannter Eingriff geht nur mit der Zeile `# Auftragsprüfung: <kennung>` und einer
Bindung durch, die `auftragspruefung_lib.pruefen(..., fuer='eingriff')` mit 0 bestätigt.

**Fail-open nur ohne Erkennung (4.5).** Kaputte Eingabe, anderes Werkzeug, keine Erkennung: keine Ausgabe, Exit 0.
Ist ein Eingriff erkannt und die Gültigkeit nicht feststellbar (Bibliothek fehlt, Transkript fehlt), sperrt der Hook.

Selbstprobe: `python sperre-eingriff-ohne-auftragspruefung.py --selbstprobe [--mutation <name>]` (nur im Repo
claudecode, sie nutzt die Probenumgebung des Werkzeugs).
"""
import json
import os
import re
import sys

HIER = os.path.dirname(os.path.abspath(__file__))
WERKZEUGE = ('Bash', 'PowerShell', 'exec', 'shell', 'local_shell')
WEG = ('Weg: python ~/.claude/scripts/auftragspruefung.py eingriff --gegenstand <system>:<art>:<name> '
       '[--quelle <datei>] [--anlass <datei>:<zeile>], Auftragsprüfer als Subagent (general-purpose, model opus) mit '
       'dem ausgegebenen Kurzprompt, ablegen, ausfuehrung (Inspektor und Codex), dann den Befehl mit der Zeile '
       '„# Auftragsprüfung: <kennung>“ ausführen. Meldet die Erkennung fälschlich einen Eingriff: '
       'auftragspruefung.py fehlalarm --befehl-datei <datei>.')
REGEL = ('Gesperrt (ADR-2026-12-15-224158, Jürgen: „sperren“): Vor jedem Eingriff mit Wirkung auf den Betrieb, '
         'vor Git-Historie und Löschen urteilt zuerst ein unabhängiger Auftragsprüfer; ohne gültige Bindung keine '
         'Ausführung, auch nicht unter Dauerfreigabe, mit Jürgens Ja im Chat oder mit einem Sprachbeleg. ')
GROB = re.compile(r'\b(?:Set|New|Remove|Add|Disable|Enable)-(?:AD|Mg|Msol|AzureAD|Entra|Mailbox|DnsServer|Crm)\w*|'
                  r'\bgit\b[^\n]*\b(?:push[^\n]*--force|reset[^\n]*--hard|rebase|commit[^\n]*--amend|stash\s+drop|'
                  r'clean\s+-\w*f|branch\s+-D)\b|\brm\s+-\w*r\w*f|\bRemove-Item\b[^\n]*-Recurse|'
                  r'\bpac\s+solution\s+(?:import|delete|upgrade)', re.I)
FREIGABE_AKTION = re.compile(r'(?:sprachzugang-freigabe|freigabe_auftrag)\.py["\']?\s+aktion\b')
WORTLAUT_ARG = re.compile(r'--wortlaut-datei[ =]+(?:"([^"]+)"|\'([^\']+)\'|(\S+))')


def _mutation(name):
    return bool(os.environ.get('AUFTRAGSPRUEFUNG_SELBSTPROBE')) and os.environ.get('AUFTRAGSPRUEFUNG_MUTATION') == name


def deny(grund):
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': grund}}


def lade_lib():
    sys.path.insert(0, HIER)
    try:
        import auftragspruefung_lib
        return auftragspruefung_lib
    except Exception:  # noqa: BLE001 - jede Importstörung heißt: nicht feststellbar
        return None


def befehl_aus(daten):
    inp = daten.get('tool_input') or {}
    if not isinstance(inp, dict):
        return None
    b = inp.get('command', inp.get('cmd'))
    if isinstance(b, list):
        b = ' '.join(str(x) for x in b)
    return b if isinstance(b, str) else None


def ist_codex(daten):
    """Codex meldet jeden Shell-Aufruf als `Bash`, auch wenn er unter Windows in pwsh läuft (gemessen 18.12.2026,
    codex-cli 0.170.0: `tool_name` `Bash`, Felder `turn_id` und `transcript_path` unter `.codex/sessions`)."""
    tp = str(daten.get('transcript_path') or '')
    return 'turn_id' in daten or bool(re.search(r'[\\/]\.codex[\\/]', tp))


def erkennung(lib, tool, befehl, cwd, wurzel, codex=False):
    anl = list(lib.erkennung(tool, befehl, cwd, wurzel) or [])
    if codex and tool == 'Bash' and lib.MUTATION != 'codex-beide-aus':
        # Bei Codex ist die Shell nicht am Werkzeugnamen ablesbar: beide Lesarten, nie lockerer als eine davon
        anl += [a for a in lib.erkennung('PowerShell', befehl, cwd, wurzel) or [] if a not in anl]
    return anl


def pruefe_freigabe(lib, befehl, cwd, wurzel):
    """None (nicht betroffen oder durch) oder deny-Grund."""
    if not FREIGABE_AKTION.search(befehl):
        return None
    m = WORTLAUT_ARG.search(befehl)
    if not m:
        return REGEL + 'Freigabe ohne --wortlaut-datei ist nicht prüfbar. ' + WEG
    pfad = next(g for g in m.groups() if g)
    pfad = pfad if os.path.isabs(pfad) else os.path.join(cwd or wurzel or '.', pfad)
    try:
        with open(pfad, 'rb') as f:
            text = f.read().decode('utf-8-sig')
    except (OSError, UnicodeDecodeError):
        return REGEL + 'nicht feststellbar: Wortlaut-Datei %s nicht lesbar. ' % pfad + WEG
    grund = lib.freigabe_grund(pfad, text, cwd, wurzel)
    return REGEL + grund + ' ' + WEG if grund else None


def entscheide(daten):
    if not isinstance(daten, dict) or daten.get('tool_name') not in WERKZEUGE:
        return None
    befehl = befehl_aus(daten)
    if not befehl:
        return None
    cwd = daten.get('cwd') or os.getcwd()
    lib = lade_lib()
    if lib is None or os.environ.get('AUFTRAGSPRUEFUNG_PROBE_OHNE_LIB'):
        if (GROB.search(befehl) or FREIGABE_AKTION.search(befehl)) and not _mutation('lib-aus'):
            return deny(REGEL + 'nicht feststellbar: auftragspruefung_lib.py fehlt neben dem Hook. ' + WEG)
        return None
    wurzel = lib.git_wurzel(cwd) or cwd
    g = pruefe_freigabe(lib, befehl, cwd, wurzel)
    if g:
        return deny(g)
    try:
        anl = erkennung(lib, daten.get('tool_name'), befehl, cwd, wurzel, ist_codex(daten))
    except Exception as exc:  # noqa: BLE001
        return deny(REGEL + 'nicht feststellbar: Erkennung gescheitert (%s). ' % type(exc).__name__ + WEG)
    if not anl:
        return None
    kennung = lib.kennung_aus_befehl(befehl)
    anlass = 'Erkannt: %s. ' % ', '.join(anl)
    if not kennung and lib.MUTATION != 'kennung-aus':
        return deny(REGEL + anlass + 'Der Befehl trägt keine Zeile „# Auftragsprüfung: <kennung>“. ' + WEG)
    code, gruende = lib.pruefen(wurzel, kennung, befehl=befehl, fuer='eingriff', cwd=cwd)
    if code == 0:
        return None
    if code == 3:
        return deny(REGEL + anlass + 'nicht feststellbar: ' + '; '.join(gruende) + '. ' + WEG)
    return deny(REGEL + anlass + 'Auftragsprüfung %s ungültig: %s. ' % (kennung, '; '.join(gruende)) + WEG)


def main():
    try:
        roh = sys.stdin.read()
        if not roh:
            return 0
        daten = json.loads(roh)
    except Exception:  # noqa: BLE001
        return 0
    try:
        aus = entscheide(daten)
    except Exception as exc:  # noqa: BLE001 - erkannt, aber nicht prüfbar: sperren
        b = befehl_aus(daten) if isinstance(daten, dict) else None
        aus = deny(REGEL + 'nicht feststellbar: %s. ' % type(exc).__name__ + WEG) if b and GROB.search(b) else None
    if aus is not None:
        sys.stdout.write(json.dumps(aus, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    if '--selbstprobe' in sys.argv:
        m = sys.argv[sys.argv.index('--mutation') + 1] if '--mutation' in sys.argv else None
        _lib = lade_lib()
        sys.path.insert(0, os.path.join(_lib.claudecode_klon(), 'werkzeuge', 'auftragspruefung'))
        import sperre_selbstprobe
        sys.exit(sperre_selbstprobe.main(os.path.abspath(__file__), m))
    sys.exit(main())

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
Ist ein Eingriff erkannt und die Gültigkeit nicht feststellbar (Transkript fehlt, Prüfung wirft eine Ausnahme),
sperrt der Hook. Fehlt die Bibliothek oder scheitert der Hook vor der Erkennung, geht nur ein reiner Lesebefehl durch
(`nur_lesend`).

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


# Ohne Bibliothek und nach einer Störung vor der Erkennung geht nur durch, was nachweislich nur liest
# (Abnahme Runde 1, Befund 2c): jedes Teilstück beginnt mit einem dieser Befehle; alles andere wird gesperrt.
NUR_LESEN = frozenset('''cd pushd popd ls dir pwd cat type head tail less more grep egrep fgrep rg find wc sort uniq
cut tr echo printf which where whoami hostname date printenv test [ true false stat file du df sha256sum md5sum
sha1sum diff cmp jq sed awk basename dirname realpath readlink tree column nl fold
get-childitem gci get-content gc select-string sls get-item gi get-itemproperty test-path get-location gl get-date
measure-object measure select-object select where-object where sort-object group-object format-table ft
format-list fl out-string write-output write-host get-filehash resolve-path split-path join-path convertfrom-json
convertto-json get-command gcm get-process gps get-service get-member gm foreach-object %'''.split())
GIT_LESEN = frozenset('status log diff show rev-parse ls-files ls-tree cat-file blame describe shortlog merge-base '
                      'grep fetch count-objects for-each-ref show-ref name-rev rev-list help version'.split())
TEILSTUECK = re.compile(r'\|\||&&|[;|&\n{}()`]')


def nur_lesend(befehl):
    """True, wenn jedes Teilstück des Befehls (getrennt an ; | & && || Zeilenende, Klammern und Backtick, damit
    auch Skriptblöcke und Befehlsersetzungen einzeln geprüft werden) mit einem reinen Lesebefehl beginnt. Getrennt wird
    ohne Rücksicht auf Anführungszeichen: ein Trenner im Text erzeugt ein weiteres Teilstück, das im Zweifel sperrt."""
    if _mutation('nur-lesend-aus'):
        return not GROB.search(befehl)
    for teil in TEILSTUECK.split(befehl):
        w = teil.strip()
        if not w or w.startswith('#') or w == '$':
            continue
        w = re.sub(r'^\$[\w:]+\s*=\s*', '', w)
        if not w:
            continue
        woerter = w.split()
        while woerter and re.match(r'^[A-Za-z_]\w*=', woerter[0]):
            woerter = woerter[1:]
        if not woerter:
            continue
        kopf = woerter[0].strip('"\'').lower()
        if kopf == 'git':
            rest = [x for x in woerter[1:] if not x.startswith('-')]
            unter = rest[0].lower() if rest else ''
            if unter == 'branch' and not re.search(r'\s-(?:[dDmMcC]\b|-delete|-move|-copy|-force)', w):
                continue
            if unter == 'stash' and len(rest) > 1 and rest[1].lower() in ('list', 'show'):
                continue
            if unter in GIT_LESEN:
                continue
            return False
        if kopf not in NUR_LESEN and not (kopf == 'env' and _mutation('env-lesen-aus')):
            return False
        if kopf == 'find' and re.search(r'\s-(?:delete|exec|execdir|ok|fprint)\b', w):
            return False
        if kopf == 'sed' and re.search(r'\s-(?:i|-in-place)', w):
            return False
        if kopf in ('awk', 'tee') and re.search(r'\bsystem\s*\(|\|\s*getline', w):
            return False
    return True


def _mutation(name):
    return bool(os.environ.get('AUFTRAGSPRUEFUNG_SELBSTPROBE')) and os.environ.get('AUFTRAGSPRUEFUNG_MUTATION') == name


TESTSCHALTER = ('AUFTRAGSPRUEFUNG_SELBSTPROBE', 'AUFTRAGSPRUEFUNG_MUTATION', 'AUFTRAGSPRUEFUNG_CODEX_ERSATZ',
                'AUFTRAGSPRUEFUNG_CODEX_SESSIONS', 'AUFTRAGSPRUEFUNG_PROJEKTE', 'AUFTRAGSPRUEFUNG_VORLAGEN',
                'AUFTRAGSPRUEFUNG_PROBE_OHNE_LIB', 'SPRACHZUGANG_FREIGABEN', 'SPRACHZUGANG_LOG')


def _im_probeort(pfad):
    teile = [t.lower() for t in re.split(r'[\\/]+', os.path.realpath(pfad)) if t]
    return any(a == '.git' and b == 'auftragspruefung-probe' for a, b in zip(teile, teile[1:]))


def verwerfe_testschalter(cwd):
    """Testschalter wirken nur, wenn das Arbeitsverzeichnis oder der Projektordner der Probe
    (`AUFTRAGSPRUEFUNG_PROJEKTE`) unter `.git/auftragspruefung-probe/` liegt (wie `im_probeort` der Bibliothek, hier
    ohne sie, weil sie fehlen kann); sonst werden sie vor dem Laden der Bibliothek verworfen (Abnahme Runde 1, Befund
    1a). Die Umgebung des Hooks stammt vom Harness, nicht vom geprüften Befehl; der Projektordner genügt deshalb für
    Fälle, die bewusst in einem anderen Repo oder im Temp-Ort laufen."""
    if _im_probeort(cwd or os.getcwd()) or (os.environ.get('AUFTRAGSPRUEFUNG_PROJEKTE')
                                            and _im_probeort(os.environ['AUFTRAGSPRUEFUNG_PROJEKTE'])):
        return
    if _mutation('testschalter-hook-aus'):
        return
    for n in TESTSCHALTER:
        os.environ.pop(n, None)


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
        if not nur_lesend(befehl) and not _mutation('lib-aus'):
            return deny(REGEL + 'nicht feststellbar: auftragspruefung_lib.py fehlt neben dem Hook; ohne sie geht nur '
                        'ein reiner Lesebefehl durch. ' + WEG)
        return None
    wurzel = lib.git_wurzel(cwd) or cwd
    try:
        g = pruefe_freigabe(lib, befehl, cwd, wurzel)
    except Exception as exc:  # noqa: BLE001 - Freigabeweg erkannt, Prüfung gescheitert: sperren (Befund 2b)
        if not FREIGABE_AKTION.search(befehl) or _mutation('pruefen-fehler-aus'):
            raise
        return deny(REGEL + 'nicht feststellbar: Prüfung der Freigabe gescheitert (%s). ' % type(exc).__name__ + WEG)
    if g:
        return deny(g)
    try:
        anl = erkennung(lib, daten.get('tool_name'), befehl, cwd, wurzel, ist_codex(daten))
    except Exception as exc:  # noqa: BLE001
        return deny(REGEL + 'nicht feststellbar: Erkennung gescheitert (%s). ' % type(exc).__name__ + WEG)
    if not anl:
        return None
    anlass = 'Erkannt: %s. ' % ', '.join(anl)
    try:
        kennung = lib.kennung_aus_befehl(befehl)
        if not kennung and lib.MUTATION != 'kennung-aus':
            return deny(REGEL + anlass + 'Der Befehl trägt keine Zeile „# Auftragsprüfung: <kennung>“. ' + WEG)
        code, gruende = lib.pruefen(wurzel, kennung, befehl=befehl, fuer='eingriff', cwd=cwd)
    except Exception as exc:  # noqa: BLE001 - erkannt, Gültigkeit nicht feststellbar: sperren (4.5, Befund 2b)
        if _mutation('pruefen-fehler-aus'):
            return None
        return deny(REGEL + anlass + 'nicht feststellbar: Prüfung gescheitert (%s). ' % type(exc).__name__ + WEG)
    if code == 0:
        return None
    if code == 3:
        return deny(REGEL + anlass + 'nicht feststellbar: ' + '; '.join(gruende) + '. ' + WEG)
    return deny(REGEL + anlass + 'Auftragsprüfung %s ungültig: %s. ' % (kennung, '; '.join(gruende)) + WEG)


def aktiv():
    """Abgeschaltet seit 18.12.2026 (Jürgen: „Als erste Maßnahme die auftragsprüfung vollständig deaktivieren“,
    ADR-2026-12-18-154853 im Repo claudecode). Der Hook sperrt nur, solange die Datei
    `~/.claude/auftragspruefung-aktiv` liegt; die Selbstprobe läuft immer."""
    return os.path.isfile(os.path.join(os.path.expanduser('~'), '.claude', 'auftragspruefung-aktiv')) or \
        bool(os.environ.get('AUFTRAGSPRUEFUNG_SELBSTPROBE'))


def main():
    if not aktiv():
        return 0
    try:
        # Claude Code schickt rohes UTF-8; die Windows-Codepage machte aus „ü“ in der Kennungszeile „Ã¼“, jeder
        # gebundene Befehl galt als ohne Kennung (Befund DeutscheBahn 18.12.2026)
        b = sys.stdin.buffer.read()
        try:
            roh = b.decode('utf-8-sig')
        except UnicodeDecodeError:
            roh = b.decode('cp1252', errors='replace')
        if not roh:
            return 0
        daten = json.loads(roh)
    except Exception:  # noqa: BLE001
        return 0
    try:
        verwerfe_testschalter(daten.get('cwd') if isinstance(daten, dict) else None)
        aus = entscheide(daten)
    except Exception as exc:  # noqa: BLE001 - erkannt, aber nicht prüfbar: sperren
        b = befehl_aus(daten) if isinstance(daten, dict) else None
        aus = deny(REGEL + 'nicht feststellbar: %s. ' % type(exc).__name__ + WEG) if b and (
            GROB.search(b) if _mutation('aussen-handler-aus') else not nur_lesend(b)) else None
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

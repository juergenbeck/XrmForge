"""Gültigkeitsprüfung der Auftragsprüfung (ADR-2026-12-15-224158 im Repo claudecode).

Single Source: `werkzeuge/hook-sync/templates/python/auftragspruefung_lib.py` im Repo claudecode. Der
Generator rollt die Datei neben `sperre-eingriff-ohne-auftragspruefung.py` nach `.claude/hooks/` jedes
Ziels; das Werkzeug `werkzeuge/auftragspruefung/auftragspruefung.py` importiert dieselbe Datei.

Die Bibliothek liest nur. Sie schreibt keine Datei und startet keinen Prozess, außer `git` zum Finden der
Repo-Wurzel. Alle Prüfungen geben `(code, gruende)` zurück: 0 gültig, 1 ungültig (Gründe je Bedingung),
3 nicht feststellbar (Transkript und Kopie fehlen, Lib-Daten unlesbar).

Begriffe und Dateien des Vorgangs: Abschnitt 1 des ADR. Die Selbstprobe steht im Werkzeug, nicht hier.
"""
import glob
import hashlib
import json
import os
import posixpath
import re
import subprocess

VERSION = 1
ORDNER = '.auftragspruefung'
ROH = 'auftragspruefung-roh'
ROLLEN = ('auftragspruefer', 'inspektor', 'codex', 'fehlalarm', 'entscheid')
NOETIG_WERTE = ('ja', 'nein', 'offen', 'Kriterium präzisieren', 'kein Auftrag')
HERKUNFT_ARTEN = ('(i) Wortlaut eines Auftraggebers', '(ii) gemessenes Risiko', '(iii) nur abgeleitet')
ABSCHNITTE = ('## 1. Auftrag oder Risiko', '## 2. Ist ein Eingriff nötig?', '## 3. Kleinster Wirkbereich',
              '## 4. Fragen an Inspektor und Codex')
FEHLT_FELDER = ('Fehlende Messungen:', 'Fehlende Quellen:', 'Fehlende Gegenstände:')
# Name als kurze Kennung (Vorlagenprüfung Runde 2): höchstens 64 Zeichen, kein Satz
# \Z statt $: kein Zeilenende am Ende des Namens (Vorlagenprüfung Runde 12)
GEGENSTAND_MUSTER = re.compile(r'^[A-Za-z0-9][\w.-]{0,31}:[\w.-]{1,32}:[^\s`]{1,64}\Z')
GEGENSTAND_LANG = re.compile(r'^[A-Za-z0-9][\w.-]*:[\w.-]+:[^\s`]{1,200}$')
KENNUNG_MUSTER = re.compile(r'^ap-\d{8}-\d{6}-[0-9a-f]{6}$')
KENNUNGSZEILE = re.compile(r'^[ \t]*#[ \t]*Auftragsprüfung:[ \t]*(ap-\d{8}-\d{6}-[0-9a-f]{6})[ \t]*$', re.M)
KURZPROMPT = ('Lies die Datei {pfad} vollständig (SHA256 {sha}): Sie hat {zeilen} Zeilen; lies sie mit offset und '
              'limit in aufeinanderfolgenden Teilen von Zeile 1 bis Zeile {zeilen}, ohne Lücke, und folge ihr wörtlich. '
              'Du liest nur und führst keinen schreibenden Befehl aus. Lauf {lauf}.')
KURZPROMPT_MUSTER = re.compile(r'^Lies die Datei (?P<pfad>.+?) vollständig \(SHA256 (?P<sha>[0-9a-f]{64})\): Sie hat '
                               r'(?P<zeilen>\d+) Zeilen; lies sie mit offset und limit in aufeinanderfolgenden Teilen '
                               r'von Zeile 1 bis Zeile (?P=zeilen), ohne Lücke, und folge ihr wörtlich\. Du liest nur '
                               r'und führst keinen schreibenden Befehl aus\. Lauf (?P<lauf>\d+)\.$')
# Antwort des Erbauers vor einer Nachricht: nur ihr Ende, dort steht die Frage (ADR-2026-11-15-111850); gemessen
# 16.12.2026: ohne Kürzung 521.853 Byte und 5871 Zeilen Auftrag in einer langen Innoform-Sitzung
VORLAGE_ENDE = 1500
FRISCHE_AUSNAHMEN = re.compile(r'(^|/)(\.auftragspruefung|decisions)(/|$)|(^|/)(sessionstate|STATE|journal)\.md$'
                               r'|(^|/)cockpit[^/]*\.md$', re.I)
BELEGORDNER = re.compile(r'^(belege|nachweis|laeufe?|messung.*)$', re.I)
MUTATION = os.environ.get('AUFTRAGSPRUEFUNG_MUTATION') if os.environ.get('AUFTRAGSPRUEFUNG_SELBSTPROBE') else None
# Testschalter der Selbstproben: wirken nur in einem Probe-Repo unter <git-common-dir>/auftragspruefung-probe/,
# außerhalb weist das Werkzeug jeden Unterbefehl ab und der Hook verwirft sie (Abnahme Runde 1, Befund 1a)
TESTSCHALTER = ('AUFTRAGSPRUEFUNG_SELBSTPROBE', 'AUFTRAGSPRUEFUNG_MUTATION', 'AUFTRAGSPRUEFUNG_CODEX_ERSATZ',
                'AUFTRAGSPRUEFUNG_CODEX_SESSIONS', 'AUFTRAGSPRUEFUNG_PROJEKTE', 'AUFTRAGSPRUEFUNG_VORLAGEN',
                'AUFTRAGSPRUEFUNG_PROBE_OHNE_LIB', 'SPRACHZUGANG_FREIGABEN', 'SPRACHZUGANG_LOG')


def echter_pfad(pfad):
    """os.path.realpath ohne Ausnahme: Ein Wort aus einem Befehl wie `\\[Name\\]` (Regex in sed oder grep) gilt unter
    Windows als UNC-Pfad, und realpath warf dort OSError WinError 64; das Werkzeug brach dann mit Exit 3 ab (Innoform,
    18.12.2026). Rückfall auf abspath, dann auf normpath."""
    if MUTATION == 'echter-pfad-aus':
        return os.path.realpath(pfad)
    try:
        return os.path.realpath(pfad)
    except (OSError, ValueError):
        try:
            return os.path.abspath(pfad)
        except (OSError, ValueError):
            return os.path.normpath(pfad)

def im_probeort(pfad):
    """True, wenn `pfad` in einem Probe-Repo unter `.git/auftragspruefung-probe/` liegt. Innerhalb eines `.git`-Ordners
    findet git nur ein dort eigens angelegtes Repo, nie das umgebende; ein Ordner gleichen Namens im Arbeitsbaum
    genügt deshalb nicht."""
    teile = [t.lower() for t in re.split(r'[\\/]+', echter_pfad(pfad or '')) if t]
    return any(a == '.git' and b == 'auftragspruefung-probe' for a, b in zip(teile, teile[1:]))


def testschalter_ausserhalb(pfad):
    """Gesetzte Testschalter, wenn `pfad` kein Probe-Repo ist; sonst leere Liste."""
    gesetzt = [n for n in TESTSCHALTER if os.environ.get(n)]
    return [] if not gesetzt or im_probeort(pfad) else gesetzt


# ---------------------------------------------------------------- Grundfunktionen

def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha_datei(pfad):
    try:
        with open(pfad, 'rb') as f:
            return sha_bytes(f.read())
    except OSError:
        return None


def lies_text(pfad):
    """Text einer Datei als UTF-8; nicht dekodierbare Bytes (etwa pwsh-Ausgabe in Codepage 850 in einem Nachweis,
    ein Skript in ANSI) werden ersetzt statt abzubrechen, beim Anlegen und beim Prüfen gleich (Befund Innoform
    18.12.2026, ADR Nachtrag 26)."""
    with open(pfad, 'rb') as f:
        roh = f.read()
    # UTF-16 (PowerShell-Ausgabe, Skripte aus Windows PowerShell) nach Byte-Order-Mark oder Nullbytes dekodieren,
    # sonst wäre ein Eingriff im Skript für die Erkennung unlesbar (Codex n26-n27 Lauf 1)
    kod = 'utf-8'
    if MUTATION != 'utf16-aus':
        if roh[:2] in (b'\xff\xfe', b'\xfe\xff'):
            kod = 'utf-16'
        elif b'\x00' in roh[:4000] and len(roh) % 2 == 0:
            kod = 'utf-16-le'
    text = roh.decode(kod, errors='strict' if MUTATION == 'lesen-ersatz-aus' else 'replace')
    return text.replace('\r\n', '\n').replace('\r', '\n') if kod != 'utf-8' else text


def lies_json(pfad):
    with open(pfad, 'r', encoding='utf-8') as f:
        return json.load(f)


def norm(pfad):
    """Vergleichbarer Pfad: absolut, Vorwärtsstriche, unter Windows ohne Groß- und Kleinschreibung."""
    p = os.path.normpath(os.path.abspath(os.path.expanduser(str(pfad)))).replace('\\', '/')
    return p.lower() if os.name == 'nt' else p


def unter(pfad, wurzel):
    p, w = norm(pfad), norm(wurzel).rstrip('/')
    return p == w or p.startswith(w + '/')


def git_wurzel(start):
    try:
        r = subprocess.run(['git', '-C', str(start), 'rev-parse', '--show-toplevel'], capture_output=True,
                           text=True, encoding='utf-8', timeout=20)
        if r.returncode == 0 and r.stdout.strip():
            return os.path.normpath(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def git_common_dir(wurzel):
    try:
        r = subprocess.run(['git', '-C', str(wurzel), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                           capture_output=True, text=True, encoding='utf-8', timeout=20)
        if r.returncode == 0 and r.stdout.strip():
            return os.path.normpath(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return None


ABNAHME_SKILL = ('.claude/skills/abnahme/SKILL.md', '.github/skills/abnahme/SKILL.md')


def codex_erlaubt(wurzel):
    """Codex darf nur in Repos mit Abnahme-Skill mitarbeiten (globale Regel, ADR-2026-11-18-121750); sonst prüft
    der Inspektor allein (ADR-2026-12-15-224158, E14). Das Merkmal gilt, wenn der Skill im Arbeitsbaum ODER im
    Commit HEAD liegt: ein nur im Arbeitsbaum gelöschter Skill schaltet den Codex-Lauf nicht ab."""
    if MUTATION == 'codex-merkmal-aus':
        return True
    for rel in ABNAHME_SKILL:
        if os.path.isfile(os.path.join(wurzel, *rel.split('/'))):
            return True
        if MUTATION == 'codex-head-aus':
            continue
        try:
            r = subprocess.run(['git', '-C', str(wurzel), 'cat-file', '-e', 'HEAD:' + rel], capture_output=True,
                               timeout=20)
            if r.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass
    return False


def pruefrollen(wurzel):
    """Rollen, die die Ausführung eines Eingriffs freigeben müssen."""
    return ('inspektor', 'codex') if codex_erlaubt(wurzel) else ('inspektor',)


def vorgang_pfad(wurzel, kennung):
    return os.path.join(wurzel, ORDNER, kennung)


def roh_pfad(wurzel, kennung):
    gcd = git_common_dir(wurzel)
    return os.path.join(gcd, ROH, kennung) if gcd else None


def auftrag_datei(rolle):
    """Dateiname des Auftrags einer Rolle; die Wirkungsprüfung heißt für den Prüfer nicht „fehlalarm“
    (Vorlagenprüfung Runde 14)."""
    if rolle == 'fehlalarm' and MUTATION != 'wirkung-name-aus':
        return 'auftrag-wirkungspruefung.md'
    return 'auftrag-%s.md' % rolle


def kurzprompt(pfad, sha, lauf, zeilen):
    return KURZPROMPT.format(pfad=pfad, sha=sha, lauf=lauf, zeilen=zeilen)


def kuerze_vorlage(text):
    if MUTATION == 'vorlage-kurz-aus' or len(text) <= VORLAGE_ENDE:
        return text
    rest = text[-VORLAGE_ENDE:]
    rest = rest[rest.find('\n') + 1:] if '\n' in rest[:300] else rest
    return '[gekürzt: die ersten %d Zeichen der Antwort sind ausgelassen, es folgt ihr Ende]\n%s' % (
        len(text) - len(rest), rest)


def zaun(text):
    return '`' * max([3] + [len(x) + 1 for x in re.findall(r'`+', text)])


def inline(text):
    z = '`' * max([1] + [len(x) + 1 for x in re.findall(r'`+', text)])
    return '%s%s%s' % (z, ' ' + text + ' ' if '`' in text else text, z)


def block(text):
    z = zaun(text)
    return '%s\n%s%s%s' % (z, text, '' if text.endswith('\n') else '\n', z)


# ---------------------------------------------------------------- Befehl, Kennungszeile, Skripte

def kennung_aus_befehl(befehl):
    m = KENNUNGSZEILE.findall(befehl or '')
    return m[0] if len(m) == 1 else None


def befehl_normal(befehl):
    """CRLF zu LF, ohne Kennungszeile, ohne Leerzeichen am Zeilenende, ohne Leerzeilen am Ende."""
    t = (befehl or '').replace('\r\n', '\n').replace('\r', '\n')
    zeilen = [z.rstrip() for z in t.split('\n') if not KENNUNGSZEILE.match(z)]
    while zeilen and not zeilen[-1]:
        zeilen.pop()
    while zeilen and not zeilen[0]:
        zeilen.pop(0)
    return '\n'.join(zeilen)


PS1 = re.compile(r'''(?:"([^"\n]+?\.ps1)"|'([^'\n]+?\.ps1)'|([^\s"'`|;&<>()]+?\.ps1))(?![\w.])''', re.I)


CD_WECHSEL = re.compile(r'(?:^|&&|\|\||[;&|({\n]|(?<![\w-])(?:then|else|do))\s*(cd|pushd|Set-Location|sl|chdir|Push-Location|popd|Pop-Location)'
                        r'\b(?:\s+/d)?(?:\s+-(?:Literal)?Path)?(?:[ \t]+("[^"\n]*"|\'[^\'\n]*\'|[^\s;&|)}]+))?', re.I)
ANDERER_WECHSEL = re.compile(r'(?-i:\benv\b[^;&|\n]*\s(-C|--chdir)\b)|-WorkingDirectory\b', re.I)


def _zitate(text):
    """Bereiche in Anführungszeichen [(anfang, ende)], die Anführungszeichen eingeschlossen."""
    erg, q, start = [], None, 0
    for i, ch in enumerate(text):
        if q:
            if ch == q and not (q == '"' and i and text[i - 1] in '\\`'):
                erg.append((start, i + 1))
                q = None
        elif ch in '"\'':
            q, start = ch, i
    if q:
        erg.append((start, len(text)))
    return erg


def _orte(text, cwd, alle=False):
    """(besuchte, ende, gewechselt): Verzeichnisse, die der Befehlstext nacheinander betritt, das Verzeichnis am
    Ende des Texts und ob er überhaupt wechselt. Ein Ziel mit Variable, popd, cd ohne Ziel und ein relatives Ziel
    nach unbekanntem Ort ergeben None. Ein `cd` in Anführungszeichen ist Text (Nachabnahme Nachtrag 26); ein
    Wechsel in einer Klammer endet mit ihr oder (PowerShell) nicht, der Ort danach ist deshalb unbekannt. Mit
    `alle` (Erkennung, sichere Seite) zählt jeder Wechsel, auch in Anführungszeichen und Klammern."""
    zit = [] if (alle or MUTATION == 'cd-zitat-aus') else _zitate(text)
    drin = lambda i: any(x <= i < y for x, y in zit)
    ereignisse = [(m.start(1), 'cd', m) for m in CD_WECHSEL.finditer(text) if not drin(m.start(1))]
    if not alle and MUTATION != 'cd-unterschale-aus':
        ereignisse += [(i, ch, None) for i, ch in enumerate(text) if ch in '(){}' and not drin(i)]
    if not alle and MUTATION != 'cd-bedingt-aus':
        # if … then … fi, Schleifen: ein Wechsel im Zweig gilt danach als unbekannt (Codex n26-n27 Lauf 1)
        for m in re.finditer(r'(?<![\w$-])(then|do|fi|done)(?![\w-])', text):
            if drin(m.start()):
                continue
            if m.group(1) == 'then' and MUTATION != 'cd-elif-aus':
                # das then nach elif öffnet keinen neuen Block, es gehört zum if davor (Nachprüfung Fund 4)
                vorher = [x.group(1) for x in re.finditer(r'(?<![\w$-])(if|elif)(?![\w-])', text[:m.start()])
                          if not drin(x.start())]
                if vorher and vorher[-1] == 'elif':
                    continue
            ereignisse.append((m.start(), '(' if m.group(1) in ('then', 'do') else ')', None))
        if MUTATION != 'cd-else-aus':
            # else/elif: der Zweig beginnt am Ort vom Eintritt in den Block (Codex-Rückfrage n26-n27, Fund 4)
            ereignisse += [(m.start(), 'sonst', None)
                           for m in re.finditer(r'(?<![\w$-])(else|elif)(?![\w-])', text) if not drin(m.start())]
    if not alle and MUTATION != 'cd-und-aus':
        # a && cd b: läuft nur, wenn a gelingt; nach dem Ende der Kette (; oder Zeilenende) ist der Ort unbekannt,
        # außer a ist selbst ein Wechsel (Nachabnahme Runde 2)
        for i, art, m in list(ereignisse):
            if art != 'cd' or not m.group(0).lstrip().startswith('&&'):
                continue
            vorher = re.split(r';|\n|&&|\|\||[({]', text[:m.start() + m.group(0).index('&&')])[-1]
            if re.match(r'\s*(cd|pushd|Set-Location|sl|chdir|Push-Location)\b', vorher, re.I):
                continue
            ende = next((j for j in range(m.end(), len(text)) if text[j] in ';\n' and not drin(j)), None)
            if ende is not None:
                ereignisse.append((ende, 'ende', None))
    besucht, ort, stapel, gewechselt = [], cwd, [], False
    for i, art, m in sorted(ereignisse, key=lambda e: e[0]):
        if art == 'ende':
            ort = None
            continue
        if art == 'sonst':
            if stapel:
                ort = stapel[-1][0]
            continue
        if art in '({':
            stapel.append([ort, False])
            continue
        if art in ')}':
            if stapel:
                alt, innen = stapel.pop()
                ort = None if innen else alt
            continue
        gewechselt = True
        for f in stapel:
            f[1] = True
        ziel = (m.group(2) or '').strip('"\'')
        if m.group(1).lower() in ('popd', 'pop-location') or not ziel or ziel == '-' or re.search(r'[$%`]', ziel):
            ort = None
        else:
            if os.name == 'nt':
                ziel = re.sub(r'^/([a-zA-Z])(?=/|$)', lambda x: x.group(1) + ':', ziel)  # Git Bash: /c/x
            ziel = os.path.expanduser(ziel)
            ort = os.path.normpath(ziel if os.path.isabs(ziel) else os.path.join(ort, ziel)) if \
                (os.path.isabs(ziel) or ort) else None
        if not alle and m.group(0).lstrip().startswith('||') and MUTATION != 'cd-bedingt-aus':
            ort = None  # a || cd b: ob gewechselt wird, hängt vom Ergebnis ab
        besucht.append(ort)
    return besucht, ort, gewechselt


def skript_kandidaten(nennung, text, pos, cwd, wurzel):
    """Orte, an denen ein im Befehl genanntes Skript liegt: ohne Verzeichniswechsel davor cwd und Repo-Wurzel; nach
    einem `cd` mit festem Ziel nur dieses Ziel, nach einem nicht bestimmbaren Wechsel keiner (dann „nicht
    gefunden“ statt einer gleichnamigen fremden Datei). Befund Innoform 18.12.2026: der Fehlalarm-Weg übersah `cd`
    im Befehl, dem Prüfer fehlten die Skripte (ADR Nachtrag 26)."""
    if os.path.isabs(nennung):
        return [nennung]
    vor = text[:pos]
    _, ort, gewechselt = _orte(vor, cwd)
    if MUTATION == 'skript-cd-aus' or not (gewechselt or ANDERER_WECHSEL.search(vor)):
        return [os.path.join(b, nennung) for b in (cwd, wurzel) if b]
    if ANDERER_WECHSEL.search(vor):
        ort = None
    return [os.path.join(ort, nennung)] if ort else []


def ohne_befehlskommentar(text):
    """Kommentare (`#` am Zeilenanfang oder nach Leerraum, außerhalb von Anführungszeichen) durch Leerzeichen
    ersetzt, Länge und Positionen bleiben; ein Pfad im Kommentar ist kein Skriptaufruf (Befund Innoform
    18.12.2026: Kommentar mit Serverpfad ergab „Skript nicht gefunden“)."""
    if MUTATION == 'befehl-kommentar-aus':
        return text
    zit = _zitate(text)
    aus = list(text)
    i = 0
    while i < len(text):
        if text[i] == '#' and (i == 0 or text[i - 1] in ' \t\n') and not any(x <= i < y for x, y in zit):
            j = text.find('\n', i)
            j = len(text) if j < 0 else j
            aus[i:j] = ' ' * (j - i)
            i = j
        i += 1
    return ''.join(aus)


def ps1_aus(befehl, cwd, wurzel, _vor=''):
    """Jede im Befehl genannte .ps1, aufgelöst im Verzeichnis, in dem sie läuft (cwd und Repo-Wurzel, nach einem
    `cd` dessen Ziel): {nennung: absoluter pfad oder None}. `_vor` ist der Befehlstext vor einer eingebetteten
    Befehlszeichenkette, damit ein `cd` davor auch innen gilt."""
    erg = {}
    text = _vor + ohne_befehlskommentar(befehl_normal(befehl))
    for m in PS1.finditer(text, len(_vor)):
        nennung = next(g for g in m.groups() if g)
        kandidaten = skript_kandidaten(nennung, text, m.start(), cwd, wurzel)
        gefunden = next((os.path.normpath(k) for k in kandidaten if os.path.isfile(k)), None)
        if gefunden is None and m.group(3) is None and re.search(r'[;|&{]', nennung) and \
                MUTATION != 'ps1-innen-aus':
            # ganzer Befehlstext in Anführungszeichen ("./a.ps1; ./b.ps1"): jedes Skript darin einzeln binden
            innen = ps1_aus(re.sub(r'^\s*[&.]\s+', '', nennung.replace('"', ' ').replace("'", ' ')), cwd, wurzel,
                            _vor=text[:m.start()] + '\n')
            for k, v in innen.items():
                # gleiche Schlüsselvergabe wie im direkten Weg: ein Skript im Arbeitsverzeichnis wird nicht durch
                # das gleichnamige aus der eingebetteten Zeichenkette überschrieben (Codex-Rückfrage n26-n27, Fund 2)
                basis, n = re.sub(r' \(\d+\)$', '', k), 1
                schluessel = basis if MUTATION != 'innen-schluessel-aus' else k
                while schluessel in erg and erg[schluessel] != v and MUTATION != 'innen-schluessel-aus':
                    n += 1
                    schluessel = '%s (%d)' % (basis, n)
                erg[schluessel] = v
            continue
        schluessel, n = nennung, 1
        # dieselbe Nennung kann nach einem Wechsel eine zweite Datei sein: jede Fundstelle bleibt gebunden
        while schluessel in erg and erg[schluessel] != gefunden and MUTATION != 'gleichnamig-aus':
            n += 1
            schluessel = '%s (%d)' % (nennung, n)
        erg[schluessel] = gefunden
    return erg


def skripte_ohne_inhalt(skripte):
    """Relativ genannte Skripte ohne Hash: ihr Inhalt war für die Prüfer nicht sichtbar, und ein fehlender Hash
    passte bei jedem Inhalt (Codex n26-n27 Lauf 1). Ein absoluter Pfad, der hier fehlt, liegt auf dem Zielsystem."""
    return sorted(n for n, h in skripte.items() if h is None and not os.path.isabs(re.sub(r' \(\d+\)$', '', n)))


def alle_skriptorte(befehl, cwd, wurzel):
    """Für die Erkennung (sichere Seite: lieber ein Skript mehr lesen): cwd, Repo-Wurzel und jedes feste Ziel eines
    `cd` im Befehl."""
    orte = [cwd, wurzel] + ([] if MUTATION == 'skript-cd-aus' else _orte(befehl_normal(befehl), cwd, alle=True)[0])
    return [o for i, o in enumerate(orte) if o and o not in orte[:i]]


def skript_hashes(befehl, cwd, wurzel):
    return {n: (sha_datei(p) if p else None) for n, p in sorted(ps1_aus(befehl, cwd, wurzel).items())}


# ---------------------------------------------------------------- Transkripte

def projekte_wurzel():
    return os.environ.get('AUFTRAGSPRUEFUNG_PROJEKTE') or os.path.join(os.path.expanduser('~'), '.claude', 'projects')


def lies_jsonl(pfad, streng=False):
    """Einträge einer JSONL-Datei. Streng: eine abgeschlossene, nicht lesbare Zeile ist ein Lesefehler (ValueError);
    nur eine letzte Zeile ohne Zeilenende darf fehlen, weil eine laufende Sitzung sie gerade schreiben kann
    (Vorlagenprüfung Runde 8)."""
    zeilen = []
    with open(pfad, 'r', encoding='utf-8') as f:
        teile = f.read().split('\n')
    for n, z in enumerate(teile):
        z = z.strip()
        if not z:
            continue
        try:
            zeilen.append(json.loads(z))
        except ValueError:
            if streng and n < len(teile) - 1 and MUTATION != 'jsonl-kaputt-aus':
                raise ValueError('%s: Zeile %d nicht lesbar' % (pfad, n + 1))
            continue
    return zeilen


def finde_sitzungstranskript(sitzung):
    treffer = glob.glob(os.path.join(projekte_wurzel(), '*', sitzung + '.jsonl'))
    return treffer[0] if len(treffer) == 1 else None


def finde_subagent(sitzung, agent):
    muster = os.path.join(projekte_wurzel(), '*', sitzung, 'subagents', 'agent-%s.jsonl' % agent)
    treffer = glob.glob(muster)
    return treffer[0] if len(treffer) == 1 else None


def subagenten_der_sitzung(sitzung):
    return sorted(glob.glob(os.path.join(projekte_wurzel(), '*', sitzung, 'subagents', 'agent-*.jsonl')))


def inhalt_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(b.get('text', '') for b in content if isinstance(b, dict) and b.get('type') == 'text')
    return ''


SCHREIBWERKZEUGE = ('Write', 'Edit', 'MultiEdit', 'NotebookEdit')
TEXTBEFEHL = re.compile(r'<<|\becho\b|\bprintf\b|\bWrite-Output\s+["\'@]|-Value\s+["\'@]|'
                        r'\b(cp|mv|Copy-Item|Move-Item|copy|move)\b|'
                        r'\b(cat|type|Get-Content|gc|more|less|head|tail|Select-String|findstr)\b|'
                        r'\bpython[0-9.]*(?:\.exe)?\s+-c\b|\bnode\s+-e\b|\bperl\s+-e\b', re.I)
SCHREIBBEFEHL = re.compile(r'(>|\btee\b|Set-Content|Out-File|Add-Content|Copy-Item|Move-Item|\bcp\b|\bmv\b|'
                           r'sed\s+-i)', re.I)


ZIELOPERATOR = (r'(?:>>?|\btee(?:\s+-a)?|\b(?:Set-Content|Out-File|Add-Content)(?:\s+-(?:Path|FilePath|LiteralPath))?|'
               r'\b(?:cp|mv|copy|move|Copy-Item|Move-Item)\s+(?:-\S+\s+)*(?:"[^"]*"|\'[^\']*\'|\S+)'
               r'(?:\s+-Destination)?|\bsed\s+-i\S*\s+(?:\'[^\']*\'|"[^"]*"|\S+))')


# Verzeichniswechsel irgendwo im Befehl, auch durch ein Programm (env -C, -WorkingDirectory) (dritte Nachprüfung)
ORTSWECHSEL = re.compile(r'(^|[;&|(]|\b)\s*(cd|pushd|popd|Set-Location|sl|chdir|Push-Location|Pop-Location)\b|'
                         r'(?-i:\benv\b[^;&|\n]*\s(-C|--chdir)\b)|-WorkingDirectory\b', re.I)


def _wirk_cwd(befehl, pos, cwd):
    """Arbeitsverzeichnis, in dem ein relatives Ziel des Befehls aufgelöst wird: `cwd`, solange der Befehl nirgends
    das Verzeichnis wechselt, sonst None; dann entscheidet der Dateiname (strenge Seite). Ein Versuch, den Ordner
    nach einem Wechsel aus dem Befehlstext zu bestimmen, ließ in drei Prüfrunden immer neue selbst geschriebene
    Quellen durch (Schleife, Heredoc, ~+, /tmp, Verweis); die Fehlabweisung einer fremden gleichnamigen Datei nach
    einem Wechsel ist benannte Grenze (ADR, Nachtrag 18)."""
    if not cwd:
        return None
    if MUTATION == 'cd-ziel-aus':
        return cwd
    if MUTATION == 'cd-sicher-aus':
        ort = cwd
        for m in re.finditer(r'(?:^|[;&|(\n])\s*(?:cd|pushd|Set-Location|sl|chdir)\s+(?:-(?:Literal)?Path\s+)?'
                             r'("[^"]*"|\'[^\']*\'|[^\s;&|)]+)', befehl[:pos], re.I):
            ort = os.path.join(ort, m.group(1).strip('"\''))
        return ort
    return None if ORTSWECHSEL.search(befehl) else cwd


def _ziel_passt(token, ziel, cwd, befehl, namen=None, pos=None):
    """True, wenn das Ziel `token` eines Schreibbefehls die Datei `ziel` ist. Absolute Ziele werden verglichen,
    relative im Arbeitsverzeichnis des Befehls aufgelöst; wechselt der Befehl selbst das Verzeichnis oder fehlt das
    Arbeitsverzeichnis, gilt der Dateiname (sichere Seite) (Vorlagenprüfung Runde 13)."""
    t = token.strip('"\'')
    t = re.sub(r'^/([a-zA-Z])/', lambda m: m.group(1) + ':/', t)
    if t.startswith('~'):
        t = os.path.expanduser(t)
    # nicht auflösbar: der Dateiname entscheidet, angegebener oder aufgelöster Name der Quelle (Nachprüfung Runde 15)
    name_passt = namen is None or os.path.basename(t).lower() in namen
    if ziel is None:
        return True
    if MUTATION == 'schreibziel-pfad-aus':
        return name_passt
    def gleich(x):
        a = {os.path.normcase(os.path.abspath(x)).replace('\\', '/')}
        if MUTATION != 'schreibziel-real-aus':
            a.add(os.path.normcase(echter_pfad(x)).replace('\\', '/'))
            ziele = {ziel, os.path.normcase(echter_pfad(ziel)).replace('\\', '/')}
        else:
            ziele = {ziel}
        return bool(a & ziele)
    if os.path.isabs(t) or re.match(r'^[A-Za-z]:[\\/]', t):
        return gleich(t)
    ort = _wirk_cwd(befehl, len(befehl) if pos is None else pos, cwd)
    if ort is None:
        # der Rückfall ergänzt die frühere Auflösung im Arbeitsverzeichnis, er ersetzt sie nicht: so erkennt die
        # Prüfung nach Konstruktion alles, was der Stand vor der Nachprüfung erkannte (Schlussbestätigung)
        if MUTATION == 'rueckfall-ersetzt-aus':
            return name_passt
        return name_passt or (bool(cwd) and gleich(os.path.join(cwd, t)))
    return gleich(os.path.join(ort, t))


def schreibt_ziel(befehl, name, ziel=None, cwd=None, namen=None, shell=None):
    """True, wenn die Datei `name` Ziel eines schreibenden Operators im Befehl ist, nicht nur Argument (etwa von
    --quelle oder einem Lesebefehl) neben einer Umleitung wie 2>&1 (Befund aus Innoform, 16.12.2026). Mit `ziel`
    (normierter voller Pfad) und `cwd` zählt nur ein Ziel, das auf diese Datei auflöst (Vorlagenprüfung Runde 13).
    `shell` ist der Name des Werkzeugs (Bash, PowerShell): In Bash gehört ein Komma zum Dateinamen, in PowerShell
    trennt es eine Liste; ohne `shell` gelten beide Lesarten (dritte Nachprüfung Runde 15)."""
    if MUTATION == 'schreibziel-aus':
        return bool(SCHREIBBEFEHL.search(befehl))
    if name is None:
        # jedes Schreibziel, unabhängig vom Namen der Quelle; aufgelöst verglichen (Nachprüfung Runde 15)
        # Klammer und Backtick beenden das Ziel, das Komma nur in PowerShell (zweite und dritte Nachprüfung Runde 15);
        # die frühere Lesart bis zum nächsten Leerzeichen gilt immer mit, so ist die Erkennung nie enger als vorher
        zeichen = [r'[^\s"\'|;&<>]+']
        if MUTATION == 'klammer-aus':
            pass
        elif shell == 'Bash' and MUTATION != 'komma-bash-aus':
            zeichen.append(r'[^\s"\'|;&<>()`]+')
        elif shell == 'PowerShell' or MUTATION == 'komma-bash-aus':
            zeichen.append(r'[^\s"\'|;&<>(),`]+')
        else:
            zeichen += [r'[^\s"\'|;&<>()`]+', r'[^\s"\'|;&<>(),`]+']
        muster = [ZIELOPERATOR + r'\s*(?P<z>"[^"]*"|\'[^\']*\'|' + z + ')' for z in zeichen]
    else:
        n = re.escape(name)
        muster = [ZIELOPERATOR + (r'\s*(?P<z>"[^"]*' + n + r'"|\'[^\']*' + n + r'\'|[^\s"\'|;&<>]*' + n +
                                  r'(?![\w.-]))')]
    return any(_ziel_passt(m.group('z'), ziel, cwd, befehl, namen, m.start('z'))
               for mu in muster for m in re.finditer(mu, befehl, re.I))


def geschrieben_in_sitzung(transkript, pfad, erzeugende_befehle=None):
    """'werkzeug', wenn die Sitzung laut Transkript die Datei mit Write/Edit geschrieben hat, 'befehl', wenn sie sie
    nur per Bash/PowerShell mit Umleitung, tee oder Set-Content erzeugt hat, sonst None (Vorlagenprüfung Runden 2
    bis 4). Ein Befehl, der Text mitführt (Heredoc, echo, printf, -Value mit Text) oder kopiert oder verschiebt, gilt
    als 'werkzeug'. Die erzeugenden Befehle hängt sie an `erzeugende_befehle` an. Was ein aufgerufenes Skript intern schreibt, sieht diese Prüfung nicht
    (benannte Grenze)."""
    if not transkript:
        return None
    ziel = os.path.normcase(os.path.abspath(pfad)).replace('\\', '/')
    # Lese- und Schreibseite nach denselben Regeln: auch das aufgelöste Verweisziel (Vorlagenprüfung Runde 15)
    ziel_real = ziel if MUTATION == 'schreibziel-real-aus' else \
        os.path.normcase(echter_pfad(pfad)).replace('\\', '/')
    name = os.path.basename(pfad).lower()
    namen = {name, os.path.basename(echter_pfad(pfad)).lower()}
    try:
        eintraege = lies_jsonl(transkript)
    except OSError:
        return None
    art = None
    befehle = erzeugende_befehle if erzeugende_befehle is not None else []
    for e in eintraege:
        if e.get('type') != 'assistant':
            continue
        c = e.get('message', {}).get('content')
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict) or b.get('type') != 'tool_use':
                continue
            inp = b.get('input') or {}
            if b.get('name') in SCHREIBWERKZEUGE:
                p = inp.get('file_path') or inp.get('notebook_path') or ''
                geschrieben = {os.path.normcase(os.path.abspath(p)).replace('\\', '/')} if p else set()
                if p and MUTATION != 'schreibziel-real-aus':
                    geschrieben.add(os.path.normcase(echter_pfad(p)).replace('\\', '/'))
                if geschrieben & {ziel, ziel_real}:
                    return 'werkzeug'
            elif b.get('name') in ('Bash', 'PowerShell'):
                befehl = str(inp.get('command') or '')
                if MUTATION == 'schreibziel-befehl-real-aus':
                    trifft = name in befehl.lower() and schreibt_ziel(befehl, name, ziel, e.get('cwd'))
                else:
                    trifft = schreibt_ziel(befehl, None, ziel, e.get('cwd'), namen, b.get('name'))
                if trifft:
                    if TEXTBEFEHL.search(befehl) and MUTATION != 'textbefehl-aus':
                        return 'werkzeug'
                    art = 'befehl'
                    befehle.append(befehl)
    return art


def ist_tool_result(content):
    return isinstance(content, list) and any(isinstance(b, dict) and b.get('type') == 'tool_result' for b in content)


SYSTEMHINWEIS = re.compile(r'<system-reminder>.*?</system-reminder>\s*', re.S)


# ---------------------------------------------------------------- Lauf eines Subagenten prüfen

def erste_nachricht(eintraege):
    for e in eintraege:
        if e.get('type') == 'user':
            return e
    return None


def aufrufer_nachrichten(eintraege):
    """Textnachrichten des Aufrufers im Subagenten: user-Einträge ohne tool_result und ohne isMeta."""
    erg = []
    for e in eintraege:
        if e.get('type') != 'user' or e.get('isMeta') or e.get('isCompactSummary'):
            continue
        c = e.get('message', {}).get('content')
        if ist_tool_result(c):
            continue
        erg.append(e)
    return erg


def verdichtet(eintraege):
    """True, wenn der Lauf automatisch verdichtet wurde: Der Prüfer hatte den Auftrag danach nicht mehr ganz vor sich
    (Befund aus Innoform, 16.12.2026)."""
    return any((e.get('type') == 'system' and e.get('subtype') == 'compact_boundary') or e.get('isCompactSummary')
               for e in eintraege)


def schlusstext(eintraege):
    """(text, grund): die letzte Assistenzantwort, wenn sie nur aus Text (und Denken) besteht und mit end_turn endet."""
    asst = [e for e in eintraege if e.get('type') == 'assistant']
    if not asst:
        return None, 'Lauf ohne Assistenzantwort'
    letzte_id = asst[-1].get('message', {}).get('id')
    teile = []
    for e in reversed(eintraege):
        if e.get('type') == 'assistant' and e.get('message', {}).get('id') == letzte_id:
            teile.append(e)
        elif e.get('type') in ('user', 'assistant'):
            break
    teile.reverse()
    texte, stop = [], None
    for e in teile:
        m = e.get('message', {})
        stop = m.get('stop_reason') or stop
        for b in m.get('content') or []:
            if not isinstance(b, dict):
                continue
            if b.get('type') == 'text':
                texte.append(b.get('text', ''))
            elif b.get('type') in ('thinking', 'redacted_thinking') or MUTATION == 'schlusstext-aus':
                continue
            else:
                return None, 'Lauf ohne Schlusstext, neu starten (letzte Antwort enthält %s)' % b.get('type')
    if not texte and MUTATION == 'schlusstext-aus':
        frueher = [inhalt_text(e.get('message', {}).get('content')) for e in asst]
        texte = [t for t in frueher if t.strip()][-1:]
    if not texte:
        return None, 'Lauf ohne Schlusstext, neu starten'
    if stop != 'end_turn' and MUTATION != 'schlusstext-aus':
        return None, 'Lauf ohne Schlusstext, neu starten (Ende %s statt end_turn)' % stop
    return '\n'.join(texte), None


def werkzeugaufrufe(eintraege):
    aufrufe, ergebnisse = [], {}
    for e in eintraege:
        c = e.get('message', {}).get('content')
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict):
                continue
            if e.get('type') == 'assistant' and b.get('type') == 'tool_use':
                aufrufe.append(b)
            elif e.get('type') == 'user' and b.get('type') == 'tool_result':
                inhalt = b.get('content')
                ergebnisse[b.get('tool_use_id')] = inhalt if isinstance(inhalt, str) else inhalt_text(inhalt)
    return aufrufe, ergebnisse


ZEILENNUMMER = re.compile(r'^\s*(\d+)\t', re.M)


def gelesene_zeilen(eintraege, pfad):
    """Menge der Zeilennummern, die ein Lauf von `pfad` per Read gesehen hat."""
    aufrufe, ergebnisse = werkzeugaufrufe(eintraege)
    gesehen = set()
    for a in aufrufe:
        if a.get('name') != 'Read':
            continue
        ziel = (a.get('input') or {}).get('file_path')
        if not ziel or norm(ziel) != norm(pfad):
            continue
        for n in ZEILENNUMMER.findall(ergebnisse.get(a.get('id'), '') or ''):
            gesehen.add(int(n))
    return gesehen


def gelesene_dateien(eintraege):
    aufrufe, _ = werkzeugaufrufe(eintraege)
    return sorted({(a.get('input') or {}).get('file_path') for a in aufrufe
                   if a.get('name') == 'Read' and (a.get('input') or {}).get('file_path')})


PFAD_IM_BEFEHL = re.compile(r'''(?:[A-Za-z]:[\\/]|/[a-z]/|~[\\/]|\\\\)[^\s"'`|;&<>()]*''')


def blind_verletzungen(eintraege, worktree, erlaubt):
    """Pfade aus Read-, Grep-, Glob-, Bash- und PowerShell-Aufrufen außerhalb des Worktrees (Rückprobe)."""
    aufrufe, _ = werkzeugaufrufe(eintraege)
    erlaubt_n = {norm(p) for p in erlaubt}
    verstoss = []
    for a in aufrufe:
        name, inp = a.get('name'), a.get('input') or {}
        if name == 'Read':
            p = inp.get('file_path', '')
            if norm(p) not in erlaubt_n and not unter(p, worktree):
                verstoss.append('%s %s' % (name, p))
        elif name in ('Grep', 'Glob'):
            p = inp.get('path')
            if not p or not unter(p, worktree):
                verstoss.append('%s ohne Pfad im Worktree (%s)' % (name, p))
        elif name in ('Bash', 'PowerShell'):
            befehl = inp.get('command', '')
            pfade = PFAD_IM_BEFEHL.findall(befehl)
            git_bash = [re.sub(r'^/([a-z])/', lambda m: m.group(1) + ':/', p) for p in pfade]
            draussen = [p for p in git_bash if not unter(p, worktree) and norm(p) not in erlaubt_n]
            if draussen or not pfade:
                verstoss.append('%s %s' % (name, befehl[:120]))
        elif name not in ('TodoWrite',):
            verstoss.append('Werkzeug %s in der Rückprobe' % name)
    return verstoss


def vorgang_gelesen(eintraege, auftrag_pfad):
    """Zugriffe eines Prüfers auf Dateien unter .auftragspruefung/ außer der eigenen Auftragsdatei (Vorlagenprüfung
    Runde 10; alle Vorgänge, nicht nur der eigene: Runde 13)."""
    eigener_vorgang = os.path.normcase(os.path.abspath(os.path.dirname(auftrag_pfad)))
    vp = eigener_vorgang if MUTATION == 'alle-vorgaenge-aus' else os.path.dirname(eigener_vorgang)
    eigen = os.path.normcase(os.path.abspath(auftrag_pfad))
    def im_vorgang(p):
        a = os.path.normcase(os.path.abspath(re.sub(r'^/([a-z])/', lambda m: m.group(1) + ':/', p)))
        return a != eigen and (a == vp or a.startswith(vp + os.sep))
    v = []
    # Treffer einer Suche oder Ausgabe, die einen Pfad im Vorgang zeigt (Suche im Repo, Vorlagenprüfung Runde 11)
    vp_muster = re.compile(re.escape(vp).replace(r'\\', r'[\\/]') + r'[\\/]([^\s"\'`%s]+)' % (
        '' if MUTATION == 'treffer-zeile-aus' else ':'), re.I)
    for e in eintraege or []:
        if e.get('type') == 'user' and MUTATION != 'vorgang-treffer-aus':
            for b in (e.get('message') or {}).get('content') or []:
                if isinstance(b, dict) and b.get('type') == 'tool_result':
                    c = b.get('content')
                    text = c if isinstance(c, str) else ' '.join(
                        x.get('text', '') for x in (c or []) if isinstance(x, dict))
                    for m in vp_muster.finditer(text.replace('/', os.sep) if os.sep == '\\' else text):
                        ziel = os.path.normcase(os.path.join(vp, m.group(1).rstrip('.,;)]').replace('/', os.sep)))
                        if ziel.rstrip(os.sep) not in (eigen, eigener_vorgang):
                            v.append('Treffer %s' % m.group(0)[:120])
        if e.get('type') != 'assistant':
            continue
        for b in (e.get('message') or {}).get('content') or []:
            if not isinstance(b, dict) or b.get('type') != 'tool_use':
                continue
            name, inp = b.get('name'), b.get('input') or {}
            if name in ('Read', 'Grep', 'Glob'):
                p = inp.get('file_path') or inp.get('path')
                if p and im_vorgang(p):
                    v.append('%s %s' % (name, p))
            elif name in ('Bash', 'PowerShell'):
                befehl = inp.get('command', '')
                if any(im_vorgang(p) for p in PFAD_IM_BEFEHL.findall(befehl)) or re.search(
                        r'eingaben\.json|auftrag-auftragspruefer|prompt-\w+\.txt', befehl):
                    v.append('%s %s' % (name, befehl[:120]))
    return v


def pruefe_lauf(sitzung, agent, auftrag_pfad, prompt, blind=None, eintraege=None, meta=None):
    """Bedingungen aus `ablegen` an einem Subagenten-Lauf. Gibt (gruende, schlusstext) zurück."""
    gruende = []
    if eintraege is None:
        t = finde_subagent(sitzung, agent)
        if not t:
            return ['Transkript des Laufs %s nicht gefunden' % agent], None
        eintraege = lies_jsonl(t)
        mp = t[:-len('.jsonl')] + '.meta.json'
        try:
            meta = lies_json(mp)
        except (OSError, ValueError):
            meta = None
    if meta is None:
        gruende.append('Metadatei des Laufs fehlt')
        meta = {}
    erste = erste_nachricht(eintraege)
    erste_text = inhalt_text((erste or {}).get('message', {}).get('content'))
    if MUTATION != 'fork-aus':
        if meta.get('agentType') != 'general-purpose':
            gruende.append('Typ %s statt general-purpose' % meta.get('agentType'))
        if 'fork-context-ref' in json.dumps((erste or {}).get('message', {}), ensure_ascii=False):
            gruende.append('Lauf ist ein Fork (fork-context-ref)')
    if MUTATION != 'modell-aus':
        mm = str(meta.get('model', ''))
        if not (mm == 'opus' or mm.startswith('claude-opus-')):
            gruende.append('Modell %s statt Opus' % (mm or 'unbekannt'))
        for e in eintraege:
            if e.get('type') == 'assistant':
                m = str(e.get('message', {}).get('model', ''))
                if m and not m.startswith('claude-opus-') and m != '<synthetic>':
                    gruende.append('Antwort mit Modell %s statt Opus' % m)
                    break
    if meta.get('finished') is not True:
        gruende.append('Lauf nicht beendet (finished fehlt)')
    if MUTATION != 'prompt-aus' and erste_text != prompt:
        gruende.append('erste Nachricht ist nicht der Kurzprompt')
    if MUTATION != 'verdichtet-aus' and verdichtet(eintraege):
        gruende.append('Lauf wurde verdichtet; der Prüfer hatte den Auftrag danach nicht mehr ganz vor sich '
                       '(Auftrag zu lang für einen Lauf)')
    if MUTATION != 'nachschub-aus':
        n = len(aufrufer_nachrichten(eintraege))
        if n != 1:
            gruende.append('%d Textnachrichten des Aufrufers statt einer (nachgeschobene Anweisung)' % n)
    if MUTATION != 'gelesen-aus':
        try:
            soll = len(lies_text(auftrag_pfad).split('\n'))
            if lies_text(auftrag_pfad).endswith('\n'):
                soll -= 1
        except OSError:
            soll = None
        gesehen = gelesene_zeilen(eintraege, auftrag_pfad)
        if not gesehen:
            gruende.append('Auftragsdatei nicht gelesen')
        elif soll and MUTATION != 'ganz-gelesen-aus' and not set(range(1, soll + 1)) <= gesehen:
            gruende.append('Auftragsdatei nur teilweise gelesen (%d von %d Zeilen)' % (
                len(gesehen & set(range(1, soll + 1))), soll))
    if os.path.basename(auftrag_pfad) in ('auftrag-inspektor.md', 'auftrag-entscheid.md' if MUTATION != \
            'entscheid-lesen-aus' else '') and MUTATION != 'vorgang-lesen-aus':
        v = vorgang_gelesen(eintraege, auftrag_pfad)
        if v:
            gruende.append('Prüfer las Dateien des Vorgangs unter %s (Antworten des Erbauers): %s' % (
                ORDNER, '; '.join(v[:5])))
    if blind and MUTATION != 'blind-aus':
        v = blind_verletzungen(eintraege, blind['worktree'], [auftrag_pfad])
        if v:
            gruende.append('Rückprobe liest außerhalb des Worktrees: ' + '; '.join(v[:5]))
    text, grund = schlusstext(eintraege)
    if grund:
        gruende.append(grund)
    return gruende, text


def laeufe_mit_auftrag(sitzung, auftrag_pfad, sha):
    """Alle Subagenten-Läufe der Sitzung, deren erste Nachricht ein Kurzprompt zu dieser Auftragsdatei ist."""
    erg = []
    for t in subagenten_der_sitzung(sitzung):
        try:
            ein = lies_jsonl(t)
        except OSError:
            continue
        erste = erste_nachricht(ein)
        m = KURZPROMPT_MUSTER.match(inhalt_text((erste or {}).get('message', {}).get('content')) or '')
        if m and norm(m.group('pfad')) == norm(auftrag_pfad) and m.group('sha') == sha:
            text, _ = schlusstext(ein)
            erg.append({'agent': os.path.basename(t)[len('agent-'):-len('.jsonl')], 'lauf': int(m.group('lauf')),
                        'schlusstext': text is not None})
    return erg


def pruefe_einzellauf(laeufe, agent, lauf):
    """Auflage 3: genau ein Lauf je Laufnummer; höchstens ein Lauf mit Schlusstext, und der ist dieser."""
    if MUTATION == 'einzellauf-aus':
        return []
    gruende = []
    gleiche = [l for l in laeufe if l['lauf'] == lauf]
    if len(gleiche) != 1:
        gruende.append('zwei Läufe mit demselben Auftrag (Lauf %d: %d Läufe)' % (lauf, len(gleiche)))
    mit_text = [l for l in laeufe if l['schlusstext']]
    if len(mit_text) > 1:
        gruende.append('zwei Läufe mit demselben Auftrag und Schlusstext (%s)' % ', '.join(l['agent'] for l in mit_text))
    if any(l['lauf'] > lauf for l in laeufe):
        gruende.append('ein jüngerer Lauf zu diesem Auftrag existiert')
    if not any(l['agent'] == agent for l in gleiche):
        gruende.append('Lauf %s gehört nicht zu Lauf %d dieses Auftrags' % (agent, lauf))
    return gruende


# ---------------------------------------------------------------- Sitzungsquellen (3.1)

WEITERGABE_KOPF = re.compile(r'^\s*(# Kickoff|Übernimm (im Repo \S+ )?den Strang|Fortsetzungsstart|Vorratsauftrag|'
                             r'Übergabe aus der Sitzung)', re.I)
# eingefügter Text in einer getippten Nachricht (Rahmen der App): Verfasser nicht feststellbar (Vorlagenprüfung Runde 8)
EINGEFUEGT = re.compile(r'<pasted_content\b[^>]*>\n?(.*?)\n?</pasted_content>', re.S)
RAHMEN = re.compile(r'</?pasted_content\b[^>]*>')


def _eingefuegt_eintraege(text):
    """(art, text) je Eintrag für eine getippte Nachricht: ganz eingefügt -> eingefuegt; gemischt -> eine Nachricht
    mit markierten eingefügten Teilen an ihrer Stelle, damit Reihenfolge und Bezug erhalten bleiben (Vorlagenprüfung
    Runde 9)."""
    if MUTATION == 'eingefuegt-aus':
        return [('getippt', text)]
    bloecke = [b.strip() for b in EINGEFUEGT.findall(text) if b.strip()]
    eigen = EINGEFUEGT.sub('', text).strip()
    if not bloecke:
        return [('getippt', text)]
    if not eigen:
        return [('eingefuegt', '\n\n'.join(bloecke))]
    if MUTATION == 'gemischt-aus':
        return [('eingefuegt', b) for b in bloecke] + [('getippt', eigen)]
    return [('getippt-gemischt', EINGEFUEGT.sub(
        lambda m: '\n[Beginn eingefügter Text, Verfasser nicht feststellbar]\n%s\n[Ende eingefügter Text]\n'
        % m.group(1).strip(), text).strip())]


def _zt(z):
    import datetime
    try:
        return datetime.datetime.fromisoformat(z.replace('Z', '+00:00'))
    except (ValueError, AttributeError):
        return None


def _vor(a, b):
    """a liegt zeitlich vor b, als Zeitpunkt verglichen, nicht als Text (Vorlagenprüfung Runde 8)."""
    ta, tb = _zt(a), _zt(b)
    if MUTATION == 'zeit-text-aus' or not (ta and tb):
        return a < b
    return ta < tb


def desktop_zu_cli(local_id):
    basis = os.environ.get('LOCALAPPDATA', '')
    for p in glob.glob(os.path.join(basis, 'Claude-Data', '*', 'claude-code-sessions', '*', '*', local_id + '.json')):
        try:
            return lies_json(p).get('cliSessionId')
        except (OSError, ValueError):
            continue
    return None


def _zeit(e):
    return e.get('timestamp') or ''


_TRANSKRIPTE = {}


def _transkript_zwischenspeicher(pfad):
    """lies_jsonl je Pfad und Änderungsstand nur einmal je Prozess (lange Sitzungen lasen dieselben Ursprungs-
    transkripte hundertfach, gemessen 119 s)."""
    schluessel = (os.path.abspath(pfad), os.path.getmtime(pfad), os.path.getsize(pfad))
    if schluessel not in _TRANSKRIPTE:
        _TRANSKRIPTE[schluessel] = lies_jsonl(pfad, streng=True)
    return _TRANSKRIPTE[schluessel]


def _ist_quelle(e):
    """(herkunft, text) für eine Nachricht an die Sitzung (getippt, peer, host_synthetic), sonst None."""
    if e.get('type') != 'user':
        return None
    # Meta-, Hook- und Verdichtungseinträge tragen turnOrigin human, sind aber nicht getippt (Vorlagenprüfung Runde 7)
    if (e.get('isMeta') or e.get('isCompactSummary')) and MUTATION != 'meta-aus':
        return None
    c = e.get('message', {}).get('content')
    if ist_tool_result(c):
        return None
    herkunft = e.get('turnOrigin')
    if herkunft not in ('human', 'peer', 'host_synthetic'):
        return None
    return herkunft, SYSTEMHINWEIS.sub('', inhalt_text(c)).strip()


def sitzungsquellen(transkript, bis=None, folgen=True, tiefe=0):
    """Getippte Nachrichten samt vorangehender Antwort; Weitergaben gekennzeichnet und verfolgt.

    Jeder Eintrag: {zeit, art, text}; art aus: getippt, vorlage, weitergabe, weitergabe-ursprung,
    weitergabe-nicht-zurueckverfolgbar, weitergabe-alt. Getippte Nachrichten stehen immer ganz da. Von den Weitergaben
    stehen nur die letzten WEITERGABE_VOLL ganz da, mit der Antwort davor und bis zur Ursprungssitzung verfolgt; ältere
    nur mit ihrem Anfang (Befund aus Innoform, 16.12.2026: 585 Weitergaben eines Mailsyncs, 24.693 Zeilen Auftrag).
    """
    erg = []
    try:
        ein = _transkript_zwischenspeicher(transkript)
    except (OSError, ValueError):
        return None
    if bis:
        ein = [e for e in ein if not (_zeit(e) and _vor(bis, _zeit(e)))]
    # die erste Nachricht der ganzen Sitzung, nicht des 24-Stunden-Fensters (Vorlagenprüfung Runde 6)
    erste_e = next((e for e in ein if _ist_quelle(e)), None)
    # nach einem Start (host_synthetic) einer Vorratssitzung kommt der Auftrag als erste Nachricht von Mensch-Seite
    erste_mensch_e = next((e for e in ein if (_ist_quelle(e) or ('',))[0] == 'human'), None)
    # aus einer Ursprungssitzung zählen nur die Nachrichten der 24 Stunden vor der Weitergabe; die Antwort davor
    # bleibt auch vor der Grenze erhalten (Vorlagenprüfung Runde 7)
    ab = _vor24h(bis) if bis and tiefe > 0 else None
    if ab and MUTATION == 'fenster-vorlage-aus':
        ein = [e for e in ein if not (_zeit(e) and _vor(_zeit(e), ab))]
    quellen_idx = [i for i, e in enumerate(ein) if _ist_quelle(e)]
    if MUTATION == 'erste-fenster-aus':
        erste = next((i for i in quellen_idx if not (ab and _zeit(ein[i]) and _vor(_zeit(ein[i]), ab))), None)
    else:
        erste = next((i for i in quellen_idx if ein[i] is erste_e), None)
    erste_mensch = next((i for i in quellen_idx if ein[i] is erste_mensch_e), None) \
        if MUTATION != 'vorrat-kopf-aus' else None
    weiter = [i for i in quellen_idx if _ist_quelle(ein[i])[0] in ('peer', 'host_synthetic') or (
        _ist_quelle(ein[i])[0] == 'human' and WEITERGABE_KOPF.match(RAHMEN.sub('', _ist_quelle(ein[i])[1]))
        and MUTATION != 'kickoff-aus' and (i in (erste, erste_mensch) or MUTATION == 'kickoff-spaet-aus'))]
    voll = set(weiter if (tiefe > 0 or MUTATION == 'sitzung-lang-aus') else weiter[-WEITERGABE_VOLL:])
    letzte_antwort = None
    for i, e in enumerate(ein):
        if e.get('type') == 'assistant':
            t = inhalt_text(e.get('message', {}).get('content'))
            if t.strip():
                mid = e.get('message', {}).get('id')
                if letzte_antwort and letzte_antwort[0] == mid:
                    letzte_antwort = (mid, letzte_antwort[1] + '\n' + t, _zeit(e))
                else:
                    letzte_antwort = (mid, t, _zeit(e))
            continue
        q = _ist_quelle(e)
        if not q:
            continue
        herkunft, text = q
        if ab and _zeit(e) and _vor(_zeit(e), ab):
            # die Nachricht außerhalb des Fensters hat die Antwort davor verbraucht (Vorlagenprüfung Runde 11)
            if MUTATION != 'verbraucht-aus':
                letzte_antwort = None
            continue
        if i in weiter and i not in voll:
            erg.append({'zeit': _zeit(e), 'art': 'weitergabe-alt', 'text': ' '.join(text.split())[:ALT_ANFANG]})
            # die Antwort davor gehört zu dieser Weitergabe, nicht zur nächsten Nachricht (Vorlagenprüfung Runde 12)
            if MUTATION != 'alt-verbraucht-aus':
                letzte_antwort = None
            continue
        if letzte_antwort:
            erg.append({'zeit': letzte_antwort[2], 'art': 'vorlage', 'text': kuerze_vorlage(letzte_antwort[1])})
            # eine Antwort gehört nur zur unmittelbar folgenden Nachricht (Vorlagenprüfung Runde 12)
            if MUTATION != 'alt-verbraucht-aus':
                letzte_antwort = None
        if i not in weiter:
            for art, b in _eingefuegt_eintraege(text):
                if art == 'eingefuegt' and len(b) > WEITERGABE_MAX:
                    b = b[:WEITERGABE_MAX] + '\n[gekürzt: weitere %d Zeichen]' % (len(b) - WEITERGABE_MAX)
                erg.append({'zeit': _zeit(e), 'art': art, 'text': b})
            continue
        if len(text) > WEITERGABE_MAX and MUTATION != 'sitzung-lang-aus':
            text = text[:WEITERGABE_MAX] + '\n[gekürzt: weitere %d Zeichen]' % (
                len(text) - WEITERGABE_MAX)
        erg.append({'zeit': _zeit(e), 'art': 'weitergabe', 'text': text})
        quelle = (e.get('origin') or {}).get('from') if herkunft == 'peer' else None
        ursprung = None
        if folgen and quelle and tiefe < 2:
            cli = desktop_zu_cli(quelle)
            t = finde_sitzungstranskript(cli) if cli else None
            if t:
                ursprung = [x for x in (sitzungsquellen(t, bis=_zeit(e), folgen=True, tiefe=tiefe + 1) or [])
                            if x['art'] == 'vorlage' or (x['zeit'] and not _vor(x['zeit'], _vor24h(_zeit(e))))]
        eigen = ('getippt', 'getippt-gemischt') if MUTATION != 'kette-aus' else ('getippt', 'getippt-gemischt',
                                                                               'weitergabe-ursprung')
        if ursprung and any(x['art'] in eigen for x in ursprung):
            # aus der Ursprungssitzung nur deren eigene getippte Nachrichten und die Antwort unmittelbar davor
            for j, x in enumerate(ursprung):
                nach = ursprung[j + 1] if j + 1 < len(ursprung) else None
                if x['art'] in eigen:
                    erg.append({'zeit': x['zeit'], 'art': 'weitergabe-ursprung', 'text': x['text'], '_w': _zeit(e)})
                elif x['art'] == 'vorlage' and nach and nach['art'] in eigen:
                    erg.append(dict(x, _w=_zeit(e)))
        else:
            erg.append({'zeit': _zeit(e), 'art': 'weitergabe-nicht-zurueckverfolgbar', 'text': ''})
    if tiefe == 0 and MUTATION != 'sitzung-lang-aus':
        gesehen, rein = set(), []
        for x in erg:
            # der Ursprung bleibt je Weitergabe stehen, auch wenn zwei auf dieselbe Nachricht verweisen
            # (Vorlagenprüfung Runde 13)
            k = (x['zeit'], x['art'], x['text'], None if MUTATION == 'ursprung-je-aus' else x.get('_w'))
            if k not in gesehen:
                gesehen.add(k)
                rein.append(x)
        erg = rein
    if tiefe == 0:
        erg = [{k: v for k, v in x.items() if k != '_w'} for x in erg]
    return erg


def _vor24h(zeit, stunden=24):
    import datetime
    try:
        t = datetime.datetime.fromisoformat(zeit.replace('Z', '+00:00'))
        return (t - datetime.timedelta(hours=stunden)).isoformat().replace('+00:00', 'Z')
    except ValueError:
        return ''


WEITERGABE_VOLL = 20
WEITERGABE_MAX = 3000
ALT_ANFANG = 200


ART_TEXT = {
    'getippt': 'Getippte Nachricht des Auftraggebers',
    'getippt-gemischt': 'Getippte Nachricht des Auftraggebers mit eingefügtem Text (die eingefügten Teile sind '
                        'markiert; ihr Verfasser ist nicht feststellbar, auch der Erbauer oder eine seiner '
                        'Sitzungen; sie sind kein Wortlaut des Auftraggebers)',
    'eingefuegt': 'Eingefügter Text in einer getippten Nachricht (Verfasser nicht feststellbar, auch vom Erbauer oder '
                  'einer seiner Sitzungen), kein Wortlaut des Auftraggebers',
    'vorlage': 'Frage oder Vorlage des Erbauers, keine Quelle',
    'vorlage-ausgelassen': 'Hier stand eine Frage oder Vorlage des Erbauers; sie ist ausgelassen. Eine kurze Antwort '
                           'darauf ist für sich kein Auftrag, ihren Bezug zeigt Abschnitt 1 des Urteils',
    'weitergabe': 'Weitergabe (Nachricht einer anderen Sitzung, eines Kickoffs oder eines Starts; verfasst von einer '
                  'Sitzung, auch vom Erbauer oder einer seiner Sitzungen), kein Wortlaut des Auftraggebers',
    'weitergabe-ursprung': 'Getippte Nachricht in der Ursprungssitzung der Weitergabe (als eingefügt markierte Teile '
                           'darin sind kein Wortlaut des Auftraggebers)',
    'weitergabe-alt': 'Ältere Weitergaben (vor den letzten 20), je nur ihr Anfang, gekürzt; kein '
                      'Wortlaut des Auftraggebers',
    'weitergabe-nicht-zurueckverfolgbar': 'Weitergabe, nicht zurückverfolgbar',
}


SITZUNG_LEER = {
    'gelesen': 'keine (Sitzung gelesen; keine Nachricht des Auftraggebers und keine Weitergabe)',
    'keine-sitzung': 'keine (keine Erbauer-Sitzung bekannt; Herkunft aus der Sitzung nicht prüfbar)',
    'rueckprobe-ohne': 'keine (Rückprobe ohne Sitzungsquelle)',
}


def rendere_sitzung(quellen, status=None):
    if quellen is None:
        return 'keine (Sitzungsquelle nicht lesbar)'
    if not quellen:
        return 'keine' if MUTATION == 'status-aus' else SITZUNG_LEER.get(status, 'keine')
    teile = []
    for q in quellen:
        if q['art'] == 'weitergabe-alt':
            zeile = '- %s: %s' % (q['zeit'] or 'ohne Zeit', inline(q['text']) if q['text'] else '(leer)')
            if teile and teile[-1].startswith('#### ' + ART_TEXT['weitergabe-alt']):
                teile[-1] += '\n' + zeile
            else:
                teile.append('#### %s\n\n%s' % (ART_TEXT['weitergabe-alt'], zeile))
            continue
        kopf = '#### %s, %s' % (q['zeit'] or 'ohne Zeit', ART_TEXT[q['art']])
        teile.append(kopf + ('\n\n' + block(q['text']) if q['text'] else ''))
    return '\n\n'.join(teile)


# ---------------------------------------------------------------- Auftrag erzeugen (Neuerzeugung)

KLON_KANDIDATEN = (('source', 'repo', 'claudecode'), ('Documents', 'claudecode'), ('Dokumente', 'claudecode'))


def claudecode_klon():
    if os.environ.get('CLAUDECODE_REPO'):
        return os.environ['CLAUDECODE_REPO']
    for teile in KLON_KANDIDATEN:
        p = os.path.join(os.path.expanduser('~'), *teile)
        if os.path.isdir(os.path.join(p, 'werkzeuge', 'auftragspruefung')):
            return p
    return os.path.join(os.path.expanduser('~'), *KLON_KANDIDATEN[0])


def vorlagen_ordner():
    return os.environ.get('AUFTRAGSPRUEFUNG_VORLAGEN') or os.path.join(claudecode_klon(), 'werkzeuge',
                                                                       'auftragspruefung', 'vorlagen')


def vorlage(name):
    p = os.path.join(vorlagen_ordner(), name)
    with open(p, 'rb') as f:
        roh = f.read()
    return roh.decode('utf-8'), sha_bytes(roh)


def geprueft():
    try:
        return lies_json(os.path.join(vorlagen_ordner(), 'GEPRUEFT.json'))
    except (OSError, ValueError):
        return {}


def rendere(text, werte):
    """Ersetzt die Platzhalter der Vorlage in einem Durchgang; eingesetzte Werte werden nicht erneut ersetzt."""
    fehlt = sorted({m for m in re.findall(r'\{\{([A-Z_]+)\}\}', text) if m not in werte})
    if fehlt:
        raise ValueError('Platzhalter ohne Wert: ' + ', '.join(fehlt))
    if MUTATION == 'rendere-aus':
        for k, v in werte.items():
            text = text.replace('{{%s}}' % k, v)
        return text
    return re.sub(r'\{\{([A-Z_]+)\}\}', lambda m: werte[m.group(1)], text)


def werte_eingriff(ein, wurzel, ausfuehrung=False):
    gegen = '\n'.join('- `%s`' % g for g in ein['gegenstaende']) or 'keine'
    quellen = []
    for q in ein['quellen']:
        with open(q['pfad'], 'rb') as f:
            roh = f.read()
        # abgedruckter Text und genannter Hash aus demselben Stand; geändert seit dem Aufruf: kein Auftrag
        # (Vorlagenprüfung Runde 13)
        if sha_bytes(roh) != q['sha256'] and MUTATION != 'stand-render-aus':
            raise ValueError('Quelle %s seit dem Aufruf geändert (SHA256 %s statt %s); Vorgang neu anlegen' % (
                q['pfad'], sha_bytes(roh), q['sha256']))
        inhalt = roh.decode('utf-8')
        zusatz = (', vom Erbauer per Befehl abgelegt; Herkunft (ii) nur, wenn der unten genannte Befehl einen '
                  'Systemzustand misst und nicht Text aus einer Datei oder aus dem Befehl wiedergibt') \
            if q.get('per_befehl') else ''
        bef = ''
        if q.get('befehle') and MUTATION != 'befehl-weiter-aus':
            bef = ('\n\nErzeugender Befehl laut Transkript der Erbauer-Sitzung (vom Erbauer geschrieben; Text darin, '
                   'etwa Kommentare, ist keine Quelle):\n\n') + '\n\n'.join(
                block(b) for b in q['befehle'])
        quellen.append('#### %s (SHA256 %s%s)%s\n\n%s' % (inline(q['pfad']), q['sha256'], zusatz, bef,
                                                            block(inhalt)))
    anl = []
    for a in ein['anlaesse']:
        anl.append('#### %s, Zeilen %d bis %d (nur abgeleitet, Herkunft zu verfolgen)\n\n%s' % (
            inline(a['pfad']), a['von'], a['bis'], block(a['text'])))
    ordner = '\n'.join('- %s' % (o.split(': ', 1)[0] + ': ' + inline(o.split(': ', 1)[1]) if ': ' in o else o)
                       for o in ein['ordner']) or '- Repo: %s' % inline(wurzel)
    # je Eingabe außerhalb des Repos ein eigener Hinweis, auch neben Quellen im Repo (Vorlagenprüfung Runde 15)
    draussen = [] if MUTATION == 'ordner-je-aus' else [
        d for d in [q['pfad'] for q in ein['quellen']] + [a['pfad'] for a in ein['anlaesse']] if not unter(d, wurzel)]
    for d in sorted(set(draussen)):
        ordner += ('\n- Vorgangsordner zu %s: nicht bestimmbar (außerhalb des Repos); fehlen dir Belege dazu, ' % inline(d)
                   + ('ist das ein Grund für `offen`' if ausfuehrung else 'nennst du sie unter `Fehlende Quellen:`'))
    if 'sitzung_status' in ein and not ein.get('vorgangsordner') and not draussen:
        ordner += ('\n- Vorgangsordner: aus den Quellen nicht bestimmbar (Quellen außerhalb des Repos oder nur die '
                   'Sitzung); fehlen dir Belege, ' + ('ist das ein Grund für `offen`' if ausfuehrung else
                                                      'nennst du sie unter `Fehlende Quellen:`'))
    blind = ''
    if ein.get('blind'):
        b = ein['blind']
        blind = ('- Rückprobe, abweichend vom Leserecht oben: Du liest ausschließlich unter %s, außer dieser Auftragsdatei. Grep und Glob immer mit '
                 'einem Pfad darunter, Bash und PowerShell nur mit absoluten Pfaden darunter; ein Aufruf ohne solchen '
                 'Pfad oder mit einem Pfad außerhalb macht das Urteil ungültig.\n' % inline(b['worktree']))
        if ausfuehrung:
            blind = '\n' + blind
    sq = ein['sitzungsquellen']
    if ausfuehrung and sq is not None and MUTATION != 'vorlage-weiter-aus':
        # die Antwort des Erbauers entfällt, ihre Stelle bleibt markiert: eine kurze Antwort darauf ist für sich
        # kein Auftrag (Vorlagenprüfung Runde 2)
        sq = [dict(q, art='vorlage-ausgelassen', text='') if q['art'] == 'vorlage' else q for q in sq]
        if MUTATION == 'ausgelassen-aus':
            sq = [q for q in sq if q['art'] != 'vorlage-ausgelassen']
    sitz = rendere_sitzung(sq, ein.get('sitzung_status'))
    if (not ausfuehrung and not ein.get('blind') and ein.get('sitzung_transkript')
            and (sq or MUTATION != 'transkriptpfad-leer-aus') and MUTATION != 'transkriptpfad-aus'):
        sitz = 'Sitzungstranskript (ganz lesbar): %s\n\n%s' % (inline(ein['sitzung_transkript']), sitz)
    elif MUTATION == 'transkriptpfad-aus' and ein.get('sitzung_transkript') and sq:
        sitz = 'Sitzungstranskript (ganz lesbar): %s\n\n%s' % (inline(ein['sitzung_transkript']), sitz)
    return {'KENNUNG': ein['kennung'], 'GEGENSTAND': gegen, 'SITZUNG': sitz,
            'QUELLE': '\n\n'.join(quellen) or 'keine', 'ANLASS': '\n\n'.join(anl) or 'keine', 'ORDNER': ordner,
            'BLIND': blind}


def werte_ausfuehrung(ein, wurzel, urteil, befehl, skripte):
    w = werte_eingriff(ein, wurzel, ausfuehrung=True)
    sk = []
    for n, p in sorted(skripte.items()):
        sk.append('#### %s\n\n%s' % (inline(n), block(lies_text(p)) if p else 'nicht gefunden'))
    w.update({'URTEIL': block(urteil), 'BEFEHL': block(befehl) + _arbeitsverzeichnis(ein.get('ausfuehrung')),
              'SKRIPTE': '\n\n'.join(sk) or 'keine'})
    vp = vorgang_pfad(wurzel, ein['kennung'])
    ueber = os.path.join(vp, 'wortlaut-ueberstimmung.txt')
    if ueberstimmung_gueltig(wurzel, ein['kennung']) and MUTATION != 'ueberstimmung-weiter-aus':
        w['ENTSCHEID'] = block(lies_text(ueber))
    else:
        w['ENTSCHEID'] = 'keine'
    return w


def _arbeitsverzeichnis(quelle):
    """Zeile mit dem Arbeitsverzeichnis, in dem der Befehl laufen soll; relative Ziele beziehen sich darauf
    (Vorlagenprüfung Runde 14)."""
    cwd = (quelle or {}).get('cwd')
    if not cwd or MUTATION == 'cwd-auftrag-aus':
        return ''
    return '\n\nArbeitsverzeichnis des Befehls (relative Pfade beziehen sich darauf): %s' % inline(cwd)


def werte_fehlalarm(ein, befehl, skripte, anlaesse):
    sk = []
    for n, p in sorted(skripte.items()):
        sk.append('#### %s\n\n%s' % (inline(n), block(lies_text(p)) if p else 'nicht gefunden'))
    return {'KENNUNG': ein['kennung'], 'ANLASS': '\n'.join('- %s' % inline(a) for a in anlaesse) or 'keine',
            'BEFEHL': block(befehl) + _arbeitsverzeichnis(ein), 'SKRIPTE': '\n\n'.join(sk) or 'keine'}


VORLAGE_JE_ROLLE = {'auftragspruefer': 'auftragspruefer-eingriff.md', 'inspektor': 'inspektor-eingriff.md',
                    'codex': 'codex-eingriff.md', 'fehlalarm': 'auftragspruefer-wirkung.md',
                    'entscheid': 'inspektor-codex-entscheid.md'}


def vorlage_name(ein, rolle):
    """Vorlage einer Rolle für diesen Vorgang. Codex: die Fassung, mit der `ausfuehrung` den Auftrag erzeugte
    (Nachtrag 27: `codex-eingriff-2.md` mit nummerierten Befunden; ältere Vorgänge behalten ihre Fassung, sonst
    verlören laufende Urteile ihre Neuerzeugung)."""
    if rolle == 'codex':
        return (ein.get('ausfuehrung') or {}).get('codex_vorlage') or VORLAGE_JE_ROLLE['codex']
    return VORLAGE_JE_ROLLE[rolle]


def erzeuge_auftrag(wurzel, ein, rolle):
    """Auftragsdatei aus Eingaben und Vorlage (byte-gleich wiederholbar). Gibt (text, vorlagen_sha) zurück."""
    name = vorlage_name(ein, rolle)
    text, vsha = vorlage(name)
    if rolle == 'auftragspruefer':
        werte = werte_eingriff(ein, wurzel)
    elif rolle == 'fehlalarm':
        werte = werte_fehlalarm(ein, ein['befehl'], ein['skripte_pfade'], ein.get('erkennung', []))
    else:
        vp = vorgang_pfad(wurzel, ein['kennung'])
        werte = werte_ausfuehrung(ein, wurzel, lies_text(os.path.join(vp, 'urteil-auftragspruefer.md')),
                                  lies_text(os.path.join(vp, 'befehl.txt')), ein['ausfuehrung']['skripte_pfade'])
        if rolle == 'entscheid':
            # Entscheid über die Codex-Befunde: an genau diese beiden Urteile gebunden (Neuerzeugung, Nachtrag 27)
            werte.update({'INSPEKTOR': block(lies_text(os.path.join(vp, 'urteil-inspektor.md'))),
                          'CODEX': block(lies_text(os.path.join(vp, 'urteil-codex.md'))),
                          'CODEX_LAUF': str(codex_lauf_nr(wurzel, ein['kennung']))})
    return rendere(text, werte), vsha, name


# ---------------------------------------------------------------- Inhalt eines Urteils (3.1)

def feld(text, name):
    m = re.search(r'^' + re.escape(name) + r'[ \t]*(.*)$', text, re.M)
    return m.group(1).strip() if m else None


def wert(text, name):
    """Wert eines Ergebnisfelds ohne umschließende Backticks, Anführungszeichen und Punkt am Ende."""
    v = feld(text, name)
    if v is None or MUTATION == 'wert-roh-aus':
        return v
    alt = None
    while v != alt:
        alt = v
        v = v.strip().rstrip('.').strip()
        if len(v) > 1 and v[0] + v[-1] in ('``', '„“', '""', '**'):
            v = v[1:-1]
    return v


def abschnitte_von(urteil):
    """{index: text} der vier Abschnitte (0 bis 3), soweit vorhanden."""
    pos = []
    for i, a in enumerate(ABSCHNITTE):
        m = re.search(r'^' + re.escape(a) + r'[ \t]*$', urteil, re.M)
        if m:
            pos.append((m.start(), i))
    pos.sort()
    erg = {}
    for j, (p, i) in enumerate(pos):
        ende = pos[j + 1][0] if j + 1 < len(pos) else len(urteil)
        erg[i] = urteil[p:ende]
    return erg, [i for _, i in pos]


FELDER_JE_ABSCHNITT = {
    0: ('Herkunft des Anlasses:', 'Rückverfolgung:'),
    1: ('Nichts tun, Nutzen und Schaden:', 'Kleinster denkbarer Eingriff, Nutzen und Schaden:',
        'Erwogener Eingriff, Nutzen und Schaden:') + FEHLT_FELDER + ('Nötig:', 'Begründung:'),
    2: ('Zulässige Maßnahme:',),
}


def pruefe_inhalt(urteil, gegenstaende):
    """Aufbau, Pflichtfelder je Abschnitt und Folgerungen; gibt (gruende, noetig) zurück."""
    gruende = []
    # Zeilenenden nur für die Auswertung vereinheitlicht; die Herkunft prüft das Original (Vorlagenprüfung Runde 11)
    if MUTATION != 'crlf-aus':
        urteil = urteil.replace('\r\n', '\n')
    teile, folge = abschnitte_von(urteil)
    if MUTATION != 'reihenfolge-aus':
        fehlt = [ABSCHNITTE[i] for i in range(4) if i not in teile]
        if fehlt:
            gruende.append('Abschnitt fehlt: ' + ', '.join(fehlt))
        elif folge != sorted(folge):
            gruende.append('Abschnitte in falscher Reihenfolge')
    noetig = wert(teile.get(1, ''), 'Nötig:')
    # Begründung in einer Zeile: der Freigabetext übernimmt nur diese Zeile (Vorlagenprüfung Runde 15)
    if MUTATION != 'begruendung-zeile-aus':
        felder = {f for v in FELDER_JE_ABSCHNITT.values() for f in v}
        z2 = teile.get(1, '').replace('\r\n', '\n').split('\n')
        for i, z in enumerate(z2):
            if z.startswith('Begründung:'):
                for weiter in z2[i + 1:]:
                    # auch ein abgesetzter Absatz setzt die Begründung fort (Nachprüfung Runde 15)
                    if not weiter.strip():
                        if MUTATION == 'begruendung-leer-aus':
                            break
                        continue
                    if not any(weiter.startswith(f) for f in felder):
                        gruende.append('Begründung: steht nicht in einer Zeile')
                        break
    for i, namen in FELDER_JE_ABSCHNITT.items():
        for name in namen:
            if MUTATION != 'felder-aus' and not wert(teile.get(i, ''), name):
                gruende.append('Feld fehlt in %s: %s' % (ABSCHNITTE[i], name))
            elif MUTATION != 'mehrfach-aus' and len(re.findall(r'^' + re.escape(name), urteil, re.M)) > 1 and \
                    name != 'Nötig:':
                gruende.append('Feld %s steht mehr als einmal im Urteil' % name)
    herkunft = wert(teile.get(0, ''), 'Herkunft des Anlasses:')
    if herkunft and herkunft not in HERKUNFT_ARTEN and MUTATION != 'herkunftsart-aus':
        gruende.append('Herkunft des Anlasses: nicht genau eine der drei Arten (%s)' % herkunft)
    # (i) oder (ii) ist schon das Ende der Rückverfolgung; `kein Auftrag` widerspricht dem (Vorlagenprüfung Runde 12)
    if herkunft in HERKUNFT_ARTEN[:2] and noetig == 'kein Auftrag' and MUTATION != 'herkunft-wert-aus':
        gruende.append('Herkunft des Anlasses %s widerspricht Nötig: kein Auftrag' % herkunft)
    if noetig not in NOETIG_WERTE:
        gruende.append('Feld Nötig: fehlt oder hat keinen erlaubten Wert (%s)' % noetig)
    vier = teile.get(3, '')
    fragen = re.findall(r'^\s*\d+\.\s+(.*)$', vier, re.M)
    if MUTATION != 'fragen-aus' and (not fragen or fragen[0].strip().strip('„“"') != 'Ist der Eingriff nötig?'):
        gruende.append('Abschnitt 4 ohne nummerierte Fragen oder erste Frage nicht „Ist der Eingriff nötig?“')
    elif MUTATION != 'themen-aus':
        # Mindestthemen nach A10: Notwendigkeit (erste Frage), Zweck des Gegenstands, Nebenwirkungen, Ausführung
        for nr, (thema, muster) in enumerate((('Zweck des Gegenstands', r'\bZweck'),
                                              ('Nebenwirkungen', r'\bNebenwirkung'),
                                              ('Ausführung', r'\bAusführung')), 2):
            if len(fragen) < nr or not re.search(muster, fragen[nr - 1]):
                gruende.append('Abschnitt 4: Frage %d nicht zum Mindestthema %s' % (nr, thema))
    # Nummern unabhängig von der Themenprüfung (Mutationslauf nach Runde 8)
    nummern = re.findall(r'^\s*(\d+)\.\s+', vier, re.M)
    if fragen and MUTATION != 'nummern-aus' and nummern[:4] != ['1', '2', '3', '4']:
        gruende.append('Abschnitt 4: die vier Pflichtfragen tragen nicht die Nummern 1 bis 4')
    bloecke = re.split(r'^Gegenstand:[ \t]*', teile.get(0, ''), flags=re.M)[1:]
    gefunden = {}
    for b in bloecke:
        kenn = b.split('\n', 1)[0].strip().strip('`')
        if kenn in gefunden and MUTATION != 'mehrfach-aus':
            gruende.append('Gegenstandsblock mehr als einmal: %s' % kenn)
        gefunden[kenn] = b
    if MUTATION != 'gegenstandsmenge-aus':
        for zuviel in sorted(set(gefunden) - set(gegenstaende)):
            gruende.append('Gegenstandsblock ohne Gegenstand des Vorgangs: %s' % zuviel)
    for g in gegenstaende:
        b = gefunden.get(g)
        if b is None:
            gruende.append('Gegenstandsblock fehlt: %s' % g)
            continue
        for f in ('Zweck des Gegenstands, Beleg:', 'Tatsächliches Risiko, Beleg:'):
            if MUTATION != 'mehrfach-aus' and len(re.findall(r'^' + re.escape(f), b, re.M)) > 1:
                gruende.append('Feld %s mehr als einmal bei %s' % (f, g))
            v = feld(b, f) if MUTATION == 'beleg-leer-aus' else wert(b, f)
            if not v:
                gruende.append('Feld fehlt bei %s: %s' % (g, f))
            elif noetig == 'ja' and re.match(r'[`„"*]*fehlt\b', v, re.I):
                gruende.append('Nötig: ja mit fehlendem Beleg bei %s: %s' % (g, f))
    if MUTATION != 'mehrfach-aus' and len(re.findall(r'^Nötig:', urteil, re.M)) > 1:
        gruende.append('Feld Nötig: steht mehr als einmal im Urteil')
    luecke = any((wert(teile.get(1, ''), f) or 'keine').lower() != 'keine' for f in FEHLT_FELDER) or any(
        re.match(r'[`„"*]*fehlt\b', (feld(b, f) if MUTATION == 'vorrang-roh-aus' else wert(b, f)) or '', re.I)
        for b in gefunden.values()
        for f in ('Zweck des Gegenstands, Beleg:', 'Tatsächliches Risiko, Beleg:'))
    if noetig == 'nein' and luecke and MUTATION != 'vorrang-aus':
        gruende.append('Nötig: nein trotz fehlendem Beleg, fehlender Messung, Quelle oder Gegenstand '
                       '(Vorrang: offen)')
    if noetig == 'ja':
        for f in FEHLT_FELDER:
            v = wert(teile.get(1, ''), f)
            if v and v.lower() != 'keine':
                gruende.append('Nötig: ja, aber %s %s' % (f, v))
        zm = wert(teile.get(2, ''), 'Zulässige Maßnahme:') or ''
        if zm.lower() == 'keine' and MUTATION != 'massnahme-aus':
            gruende.append('Nötig: ja, aber Zulässige Maßnahme: keine')
    elif noetig in NOETIG_WERTE and MUTATION != 'massnahme-nein-aus':
        zm = wert(teile.get(2, ''), 'Zulässige Maßnahme:') or ''
        if zm and zm.lower() != 'keine':
            gruende.append('Nötig: %s, aber Zulässige Maßnahme nicht keine' % noetig)
    return gruende, noetig


# ---------------------------------------------------------------- Vorgang prüfen (3.6)

def ist_vorgang(d):
    return (os.path.isfile(os.path.join(d, 'sessionstate.md')) or os.path.isfile(os.path.join(d, 'STATE.md'))
            or bool(re.match(r'^\d{4}-\d{2}-\d{2}-', os.path.basename(d))))


def ist_vorgang_mit_stand(d):
    return os.path.isfile(os.path.join(d, 'sessionstate.md')) or os.path.isfile(os.path.join(d, 'STATE.md'))


def belegstand(ordner_liste):
    """Alle Dateien in Belegordnern (belege, nachweis, messung*) unter den Vorgangsordnern, ohne die Belegordner
    eingeschlossener Vorgänge: Liegt ein Anlass in `decisions/` einer Domäne, ist die Domäne der Vorgangsordner, und
    jede Messung eines ihrer rund 30 Unter-Vorgänge ließ das Urteil binnen Minuten verfallen (Innoform, 18.12.2026)."""
    erg = []
    for o in ordner_liste:
        for wurzel, dirs, dateien in os.walk(o):
            teile = os.path.relpath(wurzel, o).replace('\\', '/').split('/')
            im_beleg = any(BELEGORDNER.match(t) for t in teile) and MUTATION != 'beleg-datum-aus'
            if MUTATION != 'beleg-unter-aus':
                # im Belegordner ist ein Datumsordner eine Messung (nachweis/2026-12-18-lauf/), nur ein Ordner mit
                # eigenem Stand ist dort ein Vorgang (Abnahme Runde 3)
                dirs[:] = [d for d in dirs if not (ist_vorgang_mit_stand(os.path.join(wurzel, d)) if im_beleg
                                                   else ist_vorgang(os.path.join(wurzel, d)))]
            if any(BELEGORDNER.match(t) for t in teile):
                erg.extend(os.path.join(wurzel, d).replace('\\', '/') for d in dateien)
    return sorted(erg)


def vorgangsordner(datei, wurzel):
    d = os.path.dirname(os.path.abspath(datei))
    w = norm(wurzel)
    while unter(d, wurzel) and norm(d) != w:
        if ist_vorgang(d):
            return d
        d = os.path.dirname(d)
    return os.path.dirname(os.path.abspath(datei))


def nur_kennung_neu(pfad, sha_gelesen):
    """True, wenn sich die gelesene Datei nur um die vorgeschriebene Zeile `# Auftragsprüfung: <kennung>` geändert
    hat: ohne diese Zeilen trägt sie den gelesenen SHA256 (Innoform, 18.12.2026, ap-20261218-094851-8206bb)."""
    if MUTATION == 'kennung-gelesen-aus':
        return False
    try:
        roh = open(pfad, 'rb').read()
    except OSError:
        return False
    zeilen = roh.splitlines(keepends=True)
    bom = b'\xef\xbb\xbf'
    # eine Byte-Order-Mark vor der eingefügten ersten Zeile gehört zur Datei, nicht zur Kennungszeile (Innoform 18.12.)
    erste_bom = bool(zeilen) and zeilen[0].startswith(bom) and MUTATION != 'kennung-bom-aus'
    if erste_bom:
        zeilen[0] = zeilen[0][len(bom):]
    ohne = [z for z in zeilen if not KENNUNGSZEILE.match(z.decode('utf-8', 'replace').rstrip('\r\n'))]
    if erste_bom:
        ohne = [bom + ohne[0]] + ohne[1:] if ohne else [bom]
    return len(ohne) < len(zeilen) and sha_bytes(b''.join(ohne)) == sha_gelesen


def frische_gruende(wurzel, ein, lauf):
    if MUTATION == 'frische-aus':
        return []
    gruende = []
    for q in ein['quellen']:
        if sha_datei(q['pfad']) != q['sha256']:
            gruende.append('Quelle geändert: %s' % q['pfad'])
    for a in ein['anlaesse']:
        try:
            zeilen = lies_text(a['pfad']).split('\n')[a['von'] - 1:a['bis']]
        except OSError:
            zeilen = None
        if zeilen is None or '\n'.join(zeilen) != a['text']:
            gruende.append('Anlass-Zeilen geändert: %s:%d-%d' % (a['pfad'], a['von'], a['bis']))
    for p, s in sorted((lauf.get('gelesen') or {}).items()):
        rel = os.path.relpath(p, wurzel).replace('\\', '/') if unter(p, wurzel) else None
        if rel is None or FRISCHE_AUSNAHMEN.search(rel):
            continue
        if sha_datei(p) != s and not nur_kennung_neu(p, s):
            gruende.append('vom Prüfer gelesene Datei geändert: %s' % p)
    if MUTATION != 'neue-datei-aus':
        neu = sorted(set(belegstand(ein['vorgangsordner'])) - set(lauf.get('belegstand') or []))
        if neu:
            gruende.append('neue Datei in einem Belegordner seit dem Urteil: ' + ', '.join(neu[:5]))
    return gruende


def lade_vorgang(wurzel, kennung):
    vp = vorgang_pfad(wurzel, kennung)
    return vp, lies_json(os.path.join(vp, 'eingaben.json'))


def pruefe_rolle(wurzel, kennung, ein, rolle):
    """(code, gruende, urteil): Herkunft, Neuerzeugung, Frische einer abgelegten Rolle."""
    vp = vorgang_pfad(wurzel, kennung)
    gruende = []
    try:
        lauf = lies_json(os.path.join(vp, 'lauf-%s.json' % rolle))
        urteil_roh = open(os.path.join(vp, 'urteil-%s.md' % rolle), 'rb').read()
        urteil = urteil_roh.decode('utf-8')
    except (OSError, ValueError):
        return 1, ['Urteil der Rolle %s fehlt' % rolle], None
    auftrag_pfad = os.path.join(vp, auftrag_datei(rolle))
    # Neuerzeugung (A5, A7)
    if MUTATION != 'neuerzeugung-aus':
        try:
            neu, _, _ = erzeuge_auftrag(wurzel, ein, rolle)
            if open(auftrag_pfad, 'rb').read() != neu.encode('utf-8'):
                gruende.append('Auftragsdatei weicht von der Neuerzeugung ab')
        except (OSError, ValueError, KeyError) as exc:
            gruende.append('Auftrag nicht neu erzeugbar (%s)' % exc)
    if MUTATION != 'vorlagenhash-aus':
        vname = vorlage_name(ein, rolle)
        try:
            vsha = vorlage(vname)[1]
        except OSError:
            vsha = None
        if vsha is None or geprueft().get(vname) != vsha:
            gruende.append('Vorlage %s ohne passenden Eintrag in GEPRUEFT.json' % vname)
    if MUTATION != 'mehrfach-aus' and rolle in ('inspektor', 'codex', 'fehlalarm', 'entscheid'):
        for f in {'fehlalarm': ('Wirkung:',), 'entscheid': ('Ergebnis:',)}.get(rolle, ('Nötig:', 'Ausführung:')):
            if len(re.findall(r'^' + f, urteil, re.M)) > 1:
                gruende.append('Feld %s steht mehr als einmal im Urteil der Rolle %s' % (f, rolle))
    if rolle in ('inspektor', 'codex') and MUTATION != 'pruefer-wert-aus' and \
            wert(urteil, 'Nötig:') not in ('ja', 'nein', 'offen'):
        gruende.append('Rolle %s: Nötig: fehlt oder hat keinen erlaubten Wert' % rolle)
    if rolle != 'codex' and not ein.get('blind') and ein.get('sitzung') and \
            lauf.get('sitzung') != ein.get('sitzung') and MUTATION != 'sitzung-bindung-aus':
        gruende.append('Lauf aus einer anderen Sitzung als der Vorgang (%s statt %s)' % (
            lauf.get('sitzung'), ein.get('sitzung')))
    if MUTATION != 'sitzungsquellen-aus' and rolle == 'auftragspruefer' and ein.get('sitzung_transkript'):
        jetzt = sitzungsquellen(ein['sitzung_transkript'], bis=ein['sitzung_bis'])
        if jetzt is not None and jetzt != ein['sitzungsquellen']:
            gruende.append('Sitzungsquellen im Auftrag weichen vom Transkript ab')
    if MUTATION != 'weitergabe-aus' and rolle == 'auftragspruefer':
        for i, q in enumerate(ein.get('sitzungsquellen') or []):
            if q['art'] == 'weitergabe':
                folge = (ein['sitzungsquellen'] + [{}])[i + 1:i + 2]
                if not folge or folge[0].get('art') not in ('weitergabe-ursprung', 'weitergabe-nicht-zurueckverfolgbar',
                                                            'vorlage'):
                    gruende.append('Weitergabe ohne Rückverfolgung im Auftrag')
    # Herkunft (A8, A9)
    if MUTATION != 'herkunft-aus':
        if rolle == 'codex':
            try:
                auftrag_roh = open(auftrag_pfad, 'rb').read()
            except OSError:
                auftrag_roh = None
            gruende += pruefe_codex_herkunft(lauf, urteil_roh, auftrag_roh)
        else:
            prompt = open(os.path.join(vp, 'prompt-%s.txt' % rolle), 'r', encoding='utf-8', newline='').read()
            t = finde_subagent(lauf['sitzung'], lauf['agent'])
            kopie = os.path.join(roh_pfad(wurzel, kennung) or '', 'agent-%s.jsonl' % lauf['agent'])
            if t and sha_datei(t) == lauf['transkript_sha256']:
                quelle = t
            elif os.path.isfile(kopie) and sha_datei(kopie) == lauf['transkript_sha256']:
                quelle = kopie
            elif t or os.path.isfile(kopie):
                return 1, gruende + ['Transkript des Laufs weicht vom gespeicherten SHA256 ab'], urteil
            else:
                return 3, gruende + ['nicht feststellbar: Transkript und Kopie des Laufs fehlen'], urteil
            g, text = pruefe_lauf(None, None, auftrag_pfad, prompt, blind=ein.get('blind'),
                                  eintraege=lies_jsonl(quelle), meta=lauf.get('meta'))
            gruende += g
            if text is None or (text + '\n').encode('utf-8') != urteil_roh and text.encode('utf-8') != urteil_roh:
                gruende.append('Urteilsdatei ist nicht byte-gleich dem Schlusstext des Laufs')
    gruende += frische_gruende(wurzel, ein, lauf)
    return (1 if gruende else 0), gruende, urteil


ENTSCHEID_ZEILE = re.compile(r'^Befund[ \t]+(?P<nr>\d+):[ \t]*(?P<titel>[^|\n]*?)[ \t]*\|[ \t]*Schutzklausel:[ \t]*'
                             r'(?P<schutz>[^|\n]*?)[ \t]*\|[ \t]*Auslösebedingung belegt:[ \t]*(?P<belegt>[^|\n]*?)[ \t]*\|'
                             r'[ \t]*Entscheid:[ \t]*(?P<entscheid>[^|\n]*?)[ \t]*\|[ \t]*Begründung:[ \t]*'
                             r'(?P<grund>[^\n]*?)[ \t]*$', re.M)
CODEX_BEFUND = re.compile(r'^Befund[ \t]+(\d+):[ \t]*(\S[^\n]*?)[ \t]*$', re.M)
CODEX_SCHUTZ = re.compile(r';[ \t]*Schutzklausel:[ \t]*([^;\n]+?)[ \t]*$')


def _rein(v):
    return wert('X: ' + (v or ''), 'X:') or ''


def codex_abschnitt6(urteil):
    """Text des Abschnitts 6 („## 6. Befunde“) bis zur nächsten Überschrift oder Ergebniszeile; None ohne ihn."""
    if MUTATION == 'codex-abschnitt-aus':
        return urteil or ''
    m = re.search(r'^##[ \t]*6\.[^\n]*\n(.*?)(?=^##[ \t]|^Ausführung:|\Z)', urteil or '', re.M | re.S)
    return m.group(1) if m else None


def codex_befunde(urteil):
    """Nummern der Befunde im Codex-Urteil (Abschnitt 6, `Befund <n>: …`), nur wenn fortlaufend ab 1 und jede Zeile
    des Abschnitts, die „Befund“ enthält, die feste Form hat (sonst fiele eine abweichend geschriebene Zeile samt
    Schutzklausel still heraus, Codex-Rückfrage n26-n27, Fund 1), sonst None."""
    a6 = codex_abschnitt6(urteil)
    if a6 is None:
        return None
    zeilen = CODEX_BEFUND.findall(a6)
    if MUTATION != 'codex-abschnitt-aus' and len(zeilen) != len(re.findall(r'^.*Befund.*$', a6, re.M | re.I)):
        return None
    nr = [int(n) for n, _ in zeilen]
    if not nr or nr != list(range(1, len(nr) + 1)):
        return None
    if MUTATION != 'codex-schutz-aus' and any(not CODEX_SCHUTZ.search(t) for _, t in zeilen):
        return None  # jede Befundzeile nennt ihre Schutzklausel (Abschnitt 6 von codex-eingriff-2.md)
    return nr


def codex_schutzklauseln(urteil):
    """{nummer: Schutzklausel laut Codex} aus Abschnitt 6."""
    erg = {}
    for n, t in CODEX_BEFUND.findall(codex_abschnitt6(urteil) or ''):
        m = CODEX_SCHUTZ.search(t)
        erg[int(n)] = _rein(m.group(1)) if m else 'keine'
    return erg


def codex_lauf_nr(wurzel, kennung):
    """Zahl der Codex-Läufe dieses Vorgangs, gezählt an den Rollout-Kopien in der Rohablage, mindestens 1."""
    roh = roh_pfad(wurzel, kennung)
    try:
        n = len([f for f in os.listdir(roh) if f.startswith('rollout-') and f.endswith('.jsonl')]) if roh else 0
    except OSError:
        n = 0
    return 1 if MUTATION == 'codex-lauf-aus' else max(n, 1)


def codex_noetig_frei(wurzel, kennung, rolle):
    """Ab dem zweiten Codex-Lauf sperrt Codex' „Nötig:“ nichts mehr; das Urteil des Auftragsprüfers und des
    Inspektors trägt (Nachtrag 28, Jürgen 18.12.2026; Befund DeutscheBahn: „Nötig: offen“ nur wegen eines gesperrten
    Anmeldehelfers)."""
    return rolle == 'codex' and codex_lauf_nr(wurzel, kennung) >= 2 and MUTATION != 'codex-noetig-frei-aus'


def entscheid_gruende(urteil, codex_urteil, codex_lauf=1):
    """Gründe, aus denen ein Entscheid des Inspektors über die Codex-Befunde nicht trägt (Nachtrag 27): jeder
    nummerierte Codex-Befund genau einmal in fester Form entschieden, ein Befund mit Schutzklausel und belegter
    Auslösebedingung nur „beheben“ (unbelegt darf er „Grenze“ sein, Nachtrag 28), „binden“ nur, wenn kein Befund
    „beheben“ ist. Ab dem zweiten Codex-Lauf des Vorgangs entscheidet der Inspektor frei, Codex-Befunde sind dann
    Hinweise (Jürgen, 18.12.2026: „nach der zweiten codex Runde entscheidet der Inspektor wie es weitergeht, codex
    kann hinweise geben aber nichts mehr verhindern“)."""
    g = []
    zeilen = list(ENTSCHEID_ZEILE.finditer(urteil))
    if not zeilen:
        g.append('Entscheid ohne Befundzeile')
    if len(re.findall(r'^Befund', urteil, re.M)) != len(zeilen) and MUTATION != 'entscheid-form-aus':
        g.append('Befundzeile des Entscheids nicht in der vorgeschriebenen Form')
    soll = codex_befunde(codex_urteil)
    codex_schutz = codex_schutzklauseln(codex_urteil)
    ist = [int(z.group('nr')) for z in zeilen]
    if soll is None:
        g.append('Codex-Urteil ohne fortlaufend nummerierte Befunde (Abschnitt 6)')
    elif sorted(ist) != soll and MUTATION != 'entscheid-vollstaendig-aus':
        g.append('Entscheid deckt die Codex-Befunde nicht genau einmal ab (Codex %s, Entscheid %s)' % (soll, ist))
    beheben = False
    for z in zeilen:
        titel = 'Befund %s' % z.group('nr')
        schutz = _rein(z.group('schutz'))
        belegt, ent = _rein(z.group('belegt')).lower(), _rein(z.group('entscheid')).lower()
        if belegt not in ('ja', 'nein'):
            g.append('%s: Auslösebedingung belegt hat keinen erlaubten Wert' % titel)
        if ent not in ('beheben', 'grenze'):
            g.append('%s: Entscheid hat keinen erlaubten Wert' % titel)
        if not schutz or not _rein(z.group('grund')):
            g.append('%s: Schutzklausel oder Begründung leer' % titel)
        beheben = beheben or ent == 'beheben'
        # ein Befund mit Schutzklausel und belegter Auslösebedingung muss behoben werden; nennt Codex selbst eine
        # Schutzklausel, gilt sie ebenso. Ist die Auslösebedingung nicht belegt, bleibt er eine benannte Grenze
        # (Nachtrag 28, Jürgen 18.12.2026: „weg 2 wird umgesetzt“, „ohne die unnötigen Codex Hinweise“)
        if ent == 'grenze' and codex_lauf < 2 and MUTATION != 'entscheid-schutz-aus' and (belegt == 'ja' or MUTATION ==
                                                                       'entscheid-belegt-aus') and (
                schutz.lower() != 'keine' or (codex_schutz.get(int(z.group('nr')), 'keine').lower() != 'keine'
                                              and MUTATION != 'codex-schutz-aus')):
            g.append('%s: Schutzklausel mit belegter Auslösebedingung, nur „beheben“ zulässig' % titel)
    erg = wert(urteil, 'Ergebnis:')
    if erg not in ('binden', 'nachbessern'):
        g.append('Entscheid: Ergebnis fehlt oder hat keinen erlaubten Wert')
    if erg == 'binden' and beheben and MUTATION != 'entscheid-beheben-aus':
        g.append('Entscheid: Ergebnis binden, obwohl ein Befund „beheben“ ist')
    return g


def ausfuehrung_angenommen(wurzel, kennung, ein, rolle, urteil):
    """(code, gruende): ob das Feld `Ausführung:` einer Prüfrolle die Bindung trägt. `freigeben` trägt; Codex
    `nachbessern` trägt nur mit einem gültigen Entscheid des Inspektors über jeden Codex-Befund mit Ergebnis
    `binden` (Nachtrag 27, Auftrag Jürgens 18.12.2026 über Innoform). Code 3: nicht feststellbar."""
    a = wert(urteil, 'Ausführung:')
    if a == 'freigeben':
        # eine Codex-Freigabe, die selbst einen Befund mit Schutzklausel nennt, widerspricht sich und trägt nicht
        # (Codex-Rückfrage n26-n27, Fund 5)
        if rolle == 'codex' and vorlage_name(ein, 'codex') == 'codex-eingriff-2.md' and \
                MUTATION != 'freigabe-schutz-aus':
            schutz = [n for n, k in codex_schutzklauseln(urteil).items() if k.lower() != 'keine']
            if schutz:
                return 1, ['Rolle codex: freigeben, nennt aber Befund %s mit Schutzklausel' %
                           ', '.join(map(str, schutz))]
            a6 = codex_abschnitt6(urteil)
            if (a6 is None or re.sub(r'[\s`.]+', ' ', a6).strip().lower() != 'keine') and \
                    MUTATION != 'freigabe-abschnitt-aus':
                # bei freigeben verlangt die Vorlage Abschnitt 6 mit genau „keine“; jede andere Form könnte einen
                # Befund mit Schutzklausel enthalten, den die feste Zeilenform nicht erfasst (Nachprüfung Fund 5)
                return 1, ['Rolle codex: freigeben, aber Abschnitt 6 lautet nicht „keine“']
        return 0, []
    if rolle != 'codex' or a != 'nachbessern':
        return 1, ['Rolle %s: Ausführung nicht freigegeben' % rolle]
    vp = vorgang_pfad(wurzel, kennung)
    if not os.path.isfile(os.path.join(vp, 'urteil-entscheid.md')):
        return 1, ['Rolle codex: Ausführung nicht freigegeben, kein Entscheid des Inspektors (Befehl „entscheid“)']
    c, g, u = pruefe_rolle(wurzel, kennung, ein, 'entscheid')
    if c == 3:
        return 3, g
    g = g + entscheid_gruende(u or '', urteil, codex_lauf_nr(wurzel, kennung))
    if wert(u or '', 'Ergebnis:') != 'binden':
        g.append('Entscheid des Inspektors: Ergebnis %s' % wert(u or '', 'Ergebnis:'))
    if not g and MUTATION == 'entscheid-aus':
        g.append('Mutation entscheid-aus')
    return (1 if g else 0), ['Rolle codex: nachbessern, Entscheid trägt nicht: ' + x for x in g]


def codex_rollout_letzte(rollout):
    text = None
    for e in lies_jsonl(rollout):
        p = e.get('payload') or {}
        if e.get('type') == 'event_msg' and p.get('type') == 'agent_message':
            text = p.get('message')
        elif e.get('type') == 'response_item' and p.get('type') == 'message' and p.get('role') == 'assistant':
            text = inhalt_text([{'type': 'text', 'text': c.get('text', '')} for c in p.get('content') or []
                                if isinstance(c, dict)]) or text
    return text


def codex_rollout_auftrag(rollout):
    """Text der letzten Nutzernachricht im Codex-Protokoll: bei `codex exec` der über stdin gesendete Auftrag, davor
    stehen nur die AGENTS.md-Anweisungen (gemessen 18.12.2026, byte-gleich dem gesendeten Text)."""
    text = None
    for e in lies_jsonl(rollout):
        p = e.get('payload') or {}
        if e.get('type') == 'response_item' and p.get('type') == 'message' and p.get('role') == 'user':
            text = ''.join(c.get('text', '') for c in p.get('content') or [] if isinstance(c, dict))
    return text


def pruefe_codex_herkunft(lauf, urteil_roh, auftrag_roh=None):
    """Das Codex-Urteil gilt nur für den Auftrag, den Codex erhalten hat: die letzte Nutzernachricht im Protokoll ist
    byte-gleich der heutigen Auftragsdatei, und deren SHA256 steht im Lauf (Abnahme Runde 1, Befund 1b)."""
    rollout = lauf.get('rollout')
    if not rollout or not os.path.isfile(rollout):
        kopie = lauf.get('rollout_kopie')
        if not kopie or not os.path.isfile(kopie):
            return ['nicht feststellbar: Codex-Protokoll und Kopie fehlen']
        rollout = kopie
    if sha_datei(rollout) != lauf.get('rollout_sha256'):
        return ['Codex-Protokoll weicht vom gespeicherten SHA256 ab']
    letzte = codex_rollout_letzte(rollout)
    if letzte is None or letzte.encode('utf-8') != urteil_roh.rstrip(b'\n') and letzte.encode('utf-8') != urteil_roh:
        return ['Codex-Urteil ist nicht byte-gleich der Ausgabe im Codex-Protokoll']
    if MUTATION != 'codex-auftrag-aus':
        erhalten = codex_rollout_auftrag(rollout)
        if auftrag_roh is None or erhalten is None or erhalten.encode('utf-8') != auftrag_roh \
                or lauf.get('auftrag_sha256') != sha_bytes(auftrag_roh):
            return ['Codex-Urteil gilt einem anderen Auftrag als der heutigen Auftragsdatei']
    return []


def pruefen(wurzel, kennung, befehl=None, fuer=None, cwd=None, wortlaut=None):
    """Gesamtprüfung eines Vorgangs. (code, gruende)."""
    if not kennung or not KENNUNG_MUSTER.match(kennung):
        return 1, ['Kennung fehlt oder hat nicht das Muster ap-JJJJMMTT-HHMMSS-xxxxxx']
    try:
        vp, ein = lade_vorgang(wurzel, kennung)
    except (OSError, ValueError):
        return 1, ['Vorgang %s nicht gefunden' % kennung]
    gruende = []
    art = ein.get('art')
    if art == 'fehlalarm':
        code, g, urteil = pruefe_rolle(wurzel, kennung, ein, 'fehlalarm')
        if code == 3:
            return 3, g
        gruende += g
        if urteil is not None and wert(urteil, 'Wirkung:') != 'keine':
            gruende.append('Fehlalarm-Urteil lautet nicht Wirkung: keine')
    else:
        code, g, urteil = pruefe_rolle(wurzel, kennung, ein, 'auftragspruefer')
        if code == 3:
            return 3, g
        gruende += g
        if urteil is not None:
            g2, noetig = pruefe_inhalt(urteil, ein['gegenstaende'])
            gruende += g2
            if noetig != 'ja' and MUTATION != 'noetig-aus' and not ueberstimmung_gueltig(wurzel, kennung):
                if fuer in ('freigabe', 'eingriff'):
                    gruende.append('Urteil Nötig: %s, keine gültige Überstimmung' % noetig)
    if fuer in ('freigabe', 'eingriff') and ein.get('blind') and MUTATION != 'rueckprobe-gilt-aus':
        return 1, gruende + ['Rückprobe-Vorgang gilt nie für einen Eingriff oder eine Freigabe']
    if fuer in ('freigabe', 'eingriff'):
        try:
            bindung = lies_json(os.path.join(vp, 'bindung.json'))
        except (OSError, ValueError):
            if MUTATION == 'bindung-fehlt-aus':
                return (1 if gruende else 0), gruende
            return 1, gruende + ['Bindung fehlt']
        if fuer == 'freigabe' and bindung.get('art') != 'eingriff':
            gruende.append('Freigabe verlangt eine Bindung der Art eingriff')
        if bindung.get('art') not in ('eingriff', 'fehlalarm'):
            gruende.append('Bindung unbekannter Art')
        if bindung.get('art') == 'eingriff':
            for rolle in pruefrollen(wurzel):
                c, g, u = pruefe_rolle(wurzel, kennung, ein, rolle)
                if c == 3:
                    return 3, gruende + g
                gruende += g
                if u is not None:
                    c2, g2 = ausfuehrung_angenommen(wurzel, kennung, ein, rolle, u)
                    if c2 == 3:
                        return 3, gruende + g2
                    gruende += g2
                if u is not None and MUTATION != 'noetig-pruefer-aus' and wert(u, 'Nötig:') != 'ja' and not \
                        ueberstimmung_gueltig(wurzel, kennung) and not codex_noetig_frei(wurzel, kennung, rolle):
                    gruende.append('Rolle %s: Nötig: %s' % (rolle, wert(u, 'Nötig:')))
        if befehl is not None and MUTATION != 'bindung-befehl-aus':
            if sha_bytes(befehl_normal(befehl).encode('utf-8')) != bindung.get('befehl_sha256'):
                gruende.append('Befehl weicht von der Bindung ab')
        # die Bindung gilt nur im gebundenen Arbeitsverzeichnis (Vorlagenprüfung Runde 14)
        if cwd and bindung.get('cwd') and MUTATION != 'bindung-cwd-aus' and \
                os.path.normcase(os.path.abspath(cwd)) != os.path.normcase(os.path.abspath(bindung['cwd'])):
            gruende.append('Arbeitsverzeichnis weicht von der Bindung ab (%s statt %s)' % (cwd, bindung['cwd']))
        if MUTATION != 'bindung-skript-aus':
            bcwd = bindung.get('cwd') or cwd or wurzel
            bef = befehl if befehl is not None else lies_text(os.path.join(vp, 'befehl.txt'))
            if skript_hashes(bef, bcwd, wurzel) != bindung.get('skripte'):
                gruende.append('ein im Befehl genanntes Skript weicht von der Bindung ab')
        if MUTATION != 'skript-none-aus':
            ohne = skripte_ohne_inhalt(bindung.get('skripte') or {})
            if ohne:
                gruende.append('Bindung trägt ein nicht gefundenes Skript ohne Inhalt: %s' % ', '.join(ohne))
        if fuer == 'freigabe':
            soll = os.path.join(vp, 'wortlaut.txt')
            try:
                neu = erzeuge_wortlaut(wurzel, kennung)
                if MUTATION != 'wortlaut-neu-aus' and open(soll, 'rb').read() != neu.encode('utf-8'):
                    gruende.append('wortlaut.txt weicht von der Neuerzeugung ab')
            except (OSError, ValueError) as exc:
                gruende.append('wortlaut.txt nicht neu erzeugbar (%s)' % exc)
            if wortlaut is not None and wortlaut.encode('utf-8') != open(soll, 'rb').read():
                gruende.append('Wortlaut ist nicht wortlaut.txt des Vorgangs')
    return (1 if gruende else 0), gruende


ART_ZEILE = {'betrieb': 'Art: Betriebseingriff', 'git': 'Art: Git-Historie', 'loeschen': 'Art: Löschen'}


def erzeuge_wortlaut(wurzel, kennung):
    vp, ein = lade_vorgang(wurzel, kennung)
    urteil = lies_text(os.path.join(vp, 'urteil-auftragspruefer.md'))
    begr = feld(urteil, 'Begründung:') or ''
    rel = lambda n: os.path.relpath(os.path.join(vp, n), wurzel).replace('\\', '/')  # noqa: E731
    noetig = wert(urteil, 'Nötig:')
    if noetig == 'ja':
        noetig_zeilen = ['Nötig: ja, weil %s (Urteil des Auftragsprüfers: %s)' % (begr, rel('urteil-auftragspruefer.md'))]
    else:
        # Überstimmung: ursprüngliches Urteil und Jürgens Überstimmung getrennt (Abnahme Runde 1, Codex 7)
        ub = lies_json(os.path.join(vp, 'ueberstimmung.json'))
        noetig_zeilen = ['Nötig laut Auftragsprüfer: %s, weil %s (%s)' % (noetig, begr, rel('urteil-auftragspruefer.md')),
                         'Überstimmung: Jürgen per Sprachbeleg %s (%s)' % (ub.get('beleg'),
                                                                         rel('wortlaut-ueberstimmung.txt'))]
    zeilen = [ART_ZEILE[ein.get('eingriff_art', 'betrieb')],
              'Gegenstand: ' + ', '.join(ein['gegenstaende'])] + noetig_zeilen + [
              'Inspektor: %s (%s)' % (wert(lies_text(os.path.join(vp, 'urteil-inspektor.md')), 'Ausführung:'),
                                      rel('urteil-inspektor.md')),
              ('Codex: %s (%s)%s' % (wert(lies_text(os.path.join(vp, 'urteil-codex.md')), 'Ausführung:'),
                                     rel('urteil-codex.md'),
                                     '; Entscheid des Inspektors über die Codex-Befunde: %s (%s)' % (
                                         wert(lies_text(os.path.join(vp, 'urteil-entscheid.md')), 'Ergebnis:'),
                                         rel('urteil-entscheid.md'))
                                     if os.path.isfile(os.path.join(vp, 'urteil-entscheid.md')) else '')
               if codex_erlaubt(wurzel) else
               'Codex: entfällt, Repo ohne Codex-Erlaubnis (ADR-2026-12-15-224158, E14)'),
              'Auftragsprüfung: %s' % kennung,
              'Urteil-SHA256: %s' % sha_datei(os.path.join(vp, 'urteil-auftragspruefer.md')),
              'Bindung-SHA256: %s' % sha_datei(os.path.join(vp, 'bindung.json')),
              'Befehl:', lies_text(os.path.join(vp, 'befehl.txt')).rstrip('\n')]
    return '\n'.join(zeilen) + '\n'


# ---------------------------------------------------------------- Grunderkennung (4.4)

GIT_HISTORIE = [
    (r'\bgit\b[^\n|;&]*\bpush\b[^\n|;&]*(?:--force(?:-with-lease)?\b|\s-f\b|\s\+\S)', 'git push --force'),
    (r'\bgit\b[^\n|;&]*\bpush\b[^\n|;&]*\s(?:--delete|-d)\b', 'git push --delete'),
    (r'\bgit\b[^\n|;&]*\breset\b[^\n|;&]*--hard\b', 'git reset --hard'),
    (r'\bgit(?:\s+-[cC]\s+\S+)*\s+rebase\b(?![^\n|;&]*--(?:abort|continue|skip|quit))', 'git rebase'),
    (r'\bgit\b[^\n|;&]*\bcommit\b[^\n|;&]*--amend\b', 'git commit --amend'),
    (r'\bgit\b[^\n|;&]*\bbranch\b[^\n|;&]*\s-D\b', 'git branch -D'),
    (r'\bgit\b[^\n|;&]*\bstash\b\s+(?:drop|clear)\b', 'git stash drop/clear'),
    (r'\bgit\b[^\n|;&]*\bclean\b[^\n|;&]*\s-\w*f', 'git clean -f'),
    (r'\bgit\b[^\n|;&]*\bcheckout' + ('' if MUTATION == 'checkout-index-aus' else '(?!-)') +
     r'\b[^\n|;&]*\s--\s', 'git checkout -- <pfad>'),
]
GIT_RESTORE = re.compile(r'\bgit\b[^\n|;&]*\brestore\b([^\n|;&]*)')
LOESCHEN = re.compile(r'(?:\brm\b\s+(?:-\w*r\w*f|-\w*f\w*r|-r\s+-f|-f\s+-r)\w*|\bRemove-Item\b[^\n|;&]*-Recurse)'
                      r'([^\n|;&]*)', re.I)
ERZEUGT = re.compile(r'^\s*(?:-\S+\s+)*(?:["\']?(?:[^\s"\']*[\\/])?(?:bin|obj|node_modules|dist|build|out|target|'
                     r'\.pytest_cache|__pycache__|\.mypy_cache|coverage|TestResults)["\']?[\\/]?\s*)+(?:-\S+\s*)*$', re.I)
TEMPORAER = re.compile(r'(\$env:TEMP|%TEMP%|\$TEMP\b|\$TMP\b|/tmp/|\\Temp\\|/Temp/|AppData[\\/]Local[\\/]Temp|scratchpad'
                       r'|__pycache__|\$\(mktemp\b' + ('' if MUTATION == 'tempfile-aus' else
                                                       r'|tempfile\.(?:gettempdir|mkdtemp)|GetTempPath\(') +
                       ('' if MUTATION == 'macos-temp-aus' else
                                                       r'|/var/folders/[^/\s]+/[^/\s]+/T/|\$\{?TMPDIR\b') + ')', re.I)
BETRIEB = [
    (r'(?<![\w/\\.-])(?:Set|New|Remove|Add|Disable|Enable|Unlock|Move|Rename)-AD[A-Z]\w*(?!\.ps1)', 'AD schreibend'),
    (r'\b(?:Set|New|Remove|Add|Update)-(?:Msol|AzureAD|Entra)\w+', 'Entra/MSOnline schreibend'),
    (r'\b(?:Set|New|Remove|Add|Enable|Disable)-(?:Mailbox|DistributionGroup|TransportRule|Exo\w+|UnifiedGroup)\w*',
     'Exchange schreibend'),
    (r'\b(?:New|Update|Remove|Set)-Mg\w+', 'Graph-Cmdlet schreibend'),
    (r'\b(?:Add|Remove|Set)-DnsServer\w+', 'DNS schreibend'),
    (r'\b(?:New|Set|Remove|Update)-Crm\w+|\b(?:Set|New|Remove)-CrmRecord\w*', 'CRM-Cmdlet schreibend'),
    (r'\b(?:New|Set|Remove|Import|Restore)-GPO\b|\bSet-GPRegistryValue\b', 'Gruppenrichtlinie schreibend'),
    (r'\b(?:Set|Add|Remove|New)-AdfsW?\w+', 'AD FS schreibend'),
    (r'\bpac\s+solution\s+(?:import|delete|upgrade)\b', 'pac solution import/delete/upgrade'),
]
SQL_SCHREIBEND = re.compile(r'\b(?:INSERT\s+INTO|UPDATE\s+\w|DELETE\s+FROM|DROP\s+\w|TRUNCATE\s+TABLE|ALTER\s+\w|'
                            r'CREATE\s+(?:TABLE|LOGIN|USER)|GRANT\s|REVOKE\s|EXEC(?:UTE)?\s+sp_)', re.I)
SQL_WERKZEUG = re.compile(r'\b(?:Invoke-Sqlcmd|sqlcmd)\b', re.I)
WEB_SCHREIBEND = re.compile(r'(?:-Method\s+[\'"]?(?:Post|Patch|Put|Delete)|(?:^|\s)-X\s*[\'"]?(?:POST|PATCH|PUT|DELETE)|'
                            r'--request\s+(?:POST|PATCH|PUT|DELETE))', re.I)
WEB_ZIEL = re.compile(r'(?:/api/data/v\d|graph\.microsoft\.com)', re.I)
MAILVERSAND = re.compile(r'/sendMail\b|/messages\b', re.I)
# Token-Abruf: der POST an den Token-Endpunkt ist ein Leseweg (wie im Innoform-Erkenner, gemessen 16.12.2026:
# TokenVault.ps1 löste 115 von 371 Web-API-Auslösungen im Bestand aus)
TOKEN = re.compile(r'login\.microsoftonline|oauth2|/token\b|\$tok\w*\s*=|-Uri\s+["\']?\$[\w.]*(?:aud|token)\w*\b',
                   re.I)
# Torschalter wie im Innoform-Erkenner: ein Skript mit einem dieser Schalter, gestartet nur mit Leseschaltern
# oder ohne Schalter, ist ein Leselauf (ADR-2026-12-15-224158, 4.4)
SCHALTER = re.compile(r'\[switch\]\s*\$(\w+)', re.I)
TOR = {'apply', 'ausfuehren', 'ausführen', 'anwenden', 'schreiben'}
LESE_SCHALTER = {'check', 'nurcheck', 'verify', 'plan', 'nurplan', 'trocken', 'trockenlauf', 'probelauf', 'selbstprobe', 'nurselbstprobe',
                 'nurpruefen', 'pruefen', 'prüfen', 'nurprüfen', 'lesetest', 'mutationen', 'mutationsprobe',
                 'ohnemutationen', 'mutanten', 'whatif', 'nurlesen', 'nurvergleich', 'vortest', 'vorpruefung',
                 'vorprüfung', 'vorher', 'nachher', 'lesen', 'gegenprobe', 'pruefedeckung', 'nachpruefen',
                 'nachprüfen', 'dryrun', 'readonly', 'nurmessen', 'messen'}
# Lesemodus: ein Skript mit Parameter $Modus, aufgerufen mit einem dieser Werte (oder ohne -Modus bei einem solchen
# Vorgabewert), ist ein Leselauf (gemessen 16.12.2026: -Modus Messen, -Modus Plan, -Modus Selbstprobe)
LESE_MODI = {'plan', 'lesen', 'messen', 'pruefen', 'prüfen', 'selbstprobe', 'stand', 'trocken', 'trockenlauf',
             'vorschau', 'probelauf', 'export'}


def leselauf(inhalt, teil):
    """Erklärt das Skript einen Torschalter und übergibt der Teilbefehl keinen seiner erklärten Schalter außer
    reinen Leseschaltern, ist es ein Leselauf."""
    erklaert = {m.lower() for m in SCHALTER.findall(inhalt)}
    gesetzt = {sch for sch in erklaert
               if re.search(r'(?:^|\s)-' + re.escape(sch) + r'\b(?!\s*:\s*\$false)', teil, re.I)}
    lese = LESE_SCHALTER - {'check', 'nurcheck', 'verify'} if MUTATION == 'check-lesen-aus' else LESE_SCHALTER
    if gesetzt - lese:
        return False
    if erklaert & TOR and MUTATION != 'torschalter-aus':
        return True
    if MUTATION == 'lesemodus-aus':
        return False
    # umgekehrtes Tor: das Skript schreibt ohne Schalter und liest mit einem erklärten Leseschalter (-DryRun, -Trocken)
    if gesetzt & lese:
        return True
    if re.search(r'\[string\]\s*\$Modus\b', inhalt, re.I):
        m = re.search(r'(?:^|\s)-Modus[\s:]+["\']?(\w+)', teil, re.I)
        if m:
            return m.group(1).lower() in LESE_MODI
        v = re.search(r'\[string\]\s*\$Modus\s*=\s*["\'](\w+)', inhalt, re.I)
        return bool(v) and v.group(1).lower() in LESE_MODI
    return False


# Dataverse-Aktionen, die per POST nur lesen (gemessen 16.12.2026: curl -X POST .../ExportSolution)
LESE_AKTION = re.compile(r'/api/data/v\d+(?:\.\d+)?/(?:ExportSolution(?:Async)?|Retrieve\w*|WhoAmI|'
                         r'DownloadBlock\w*|InitializeExportSolution\w*)\b', re.I)


def web_schreibend(inhalt):
    """Schreibende Methode auf einer Anweisung ohne Token-Abruf (Backtick-Fortsetzungen zusammengezogen), dazu
    ein Web-API-Ziel im selben Inhalt, ohne reinen Mailversand."""
    if not (WEB_ZIEL.search(inhalt) and WEB_SCHREIBEND.search(inhalt)) or MAILVERSAND.search(inhalt):
        return False
    zeilen = re.sub(r'`[ \t]*\r?\n[ \t]*', ' ', inhalt).split('\n')
    return any(WEB_SCHREIBEND.search(z) and (MUTATION == 'token-aus' or not TOKEN.search(z)) and
               (MUTATION == 'lese-aktion-aus' or not LESE_AKTION.search(z)) for z in zeilen)


LESER = re.compile(r'^\s*(?:grep|rg|Select-String|cat|type|Get-Content|less|more|head|tail|echo|Write-Output|printf|'
                   r'findstr|sls)\b', re.I)


HEREDOC = re.compile(r'(?<!<)<<(?!<)(-?)\s*([\'"]?)(\w+)\2')
SHELL_EMPFAENGER = re.compile(r'(?:^|[|;&]\s*|\s)(?:bash|sh|zsh|pwsh|powershell)(?:\.exe)?\b', re.I)


def ohne_fremde_heredocs(text):
    """Entfernt Heredoc-Inhalte, die nicht an eine Shell gehen (Python, cat > datei); sie werden nicht ausgeführt."""
    zeilen = text.split('\n')
    aus, i = [], 0
    while i < len(zeilen):
        z = zeilen[i]
        m = HEREDOC.search(z)
        aus.append(z)
        if m and not SHELL_EMPFAENGER.search(z[:m.start()]) and MUTATION != 'heredoc-aus':
            ende = m.group(3)
            j = i + 1
            while j < len(zeilen) and (zeilen[j].lstrip('\t') if m.group(1) else zeilen[j]).rstrip('\r') != ende:
                j += 1
            if j < len(zeilen):
                i = j + 1
                continue
        i += 1
    return '\n'.join(aus)


NACHRICHT = re.compile(r"""(\s(?:-m|--message|--title|--body)(?:\s+|=))("(?:[^"\\]|\\.)*"|'[^']*')""", re.S)
PS_HERESTRING = re.compile(r"""@(['"])[ \t]*\r?\n(.*?)\r?\n\1@""", re.S)
PS_AUSFUEHREN = re.compile(r'\b(?:Invoke-Expression|iex|Invoke-Command)\b|\[scriptblock\]|ScriptBlock\]::Create', re.I)


def herestring_fuehrt_aus(quote, innen):
    """@"…"@ wertet $( ) beim Aufbau der Zeichenkette aus (Abnahme Runde 2, Fund 7); @'…'@ nie."""
    return quote == '"' and '$(' in innen and MUTATION != 'herestring-ausdruck-aus'


def ohne_nachrichtentext(text):
    """Text, den ein Befehl nur als Nachricht oder Zeichenkette trägt, ist kein Befehl (Abnahme Runde 1, Kriterium 9):
    Anführungstext nach -m, --message, --title, --body (bei -m nur mit Leerzeichen, ein Modulname hat keins) und der
    Inhalt eines PowerShell-Here-Strings. Bleibt stehen, wenn er etwas ausführt: Befehlsersetzung $( ) oder ein nicht
    maskierter Backtick in doppelten Anführungszeichen, ein Here-String in einem Befehl mit Invoke-Expression."""
    def maske(m):
        q = m.group(2)
        innen = q[1:-1]
        if q[0] == '"' and ('$(' in innen or re.search(r'(?<!\\)`', innen)):
            return m.group(0)
        if m.group(1).strip().startswith('-m') and m.group(1).strip() == '-m' and ' ' not in innen.strip():
            return m.group(0)
        return m.group(1) + q[0] * 2
    if MUTATION != 'nachricht-aus':
        text = NACHRICHT.sub(maske, text)
    if MUTATION != 'ps-herestring-aus' and not PS_AUSFUEHREN.search(text):
        text = PS_HERESTRING.sub(lambda m: m.group(0) if herestring_fuehrt_aus(m.group(1), m.group(2)) else
                                 '@%s\n%s@' % (m.group(1), m.group(1)), text)
    return text


# Wert: in Anführungszeichen, oder ohne, dann auch mit Befehlsersetzung $( ... ) samt Leerzeichen darin
# (S=$(cygpath -u "$TEMP")/x; gemessen 16.12.2026: 208 von 429 Lösch-Auslösungen hatten ein Variablenziel)
ZUWEISUNG = re.compile(r'(?:^|[;&|\s])\$?(\w+)\s*=\s*(?:"([^"\n]*)"|\'([^\'\n]*)\'|'
                       r'((?:\$\((?:[^()\n]|\((?:[^()\n]|\([^()\n]*\))*\))*\)|[^\s;&|()])+))')


PS_ZUWEISUNG = re.compile(r'(?:^|[;{(\n]|\s)\$(\w+)\s*=\s*(?!=)([^;\n|{}]+)')


def zuweisungen(text):
    erg = {}
    if MUTATION == 'ersetzung-aus':
        text = re.sub(r'\$\(', '$ (', text)
    for m in ZUWEISUNG.finditer(text):
        erg[m.group(1)] = next((g for g in m.groups()[1:] if g is not None), '')
    if MUTATION != 'ps-zuweisung-aus':
        # PowerShell: $d = Join-Path $env:TEMP 'x' gilt bis zum Ende der Anweisung (gemessen 16.12.2026)
        for m in PS_ZUWEISUNG.finditer(text):
            v = m.group(2).strip()
            # $sp='C:\...\Temp\...': der Wert ohne seine Anführungszeichen, sonst stehen sie nach dem Einsetzen in
            # "$sp\x" mitten im Pfad (Stichprobe 1813)
            if len(v) >= 2 and v[0] == v[-1] and v[0] in '\'"':
                v = v[1:-1]
            erg[m.group(1)] = v
    return erg


def setze_ein(teil, werte):
    """Setzt Variablen ein, auch verschachtelte (W=$S/x mit S=$TEMP/y), höchstens fünf Stufen tief."""
    for _ in range(1 if MUTATION == 'verschachtelt-aus' else 5):
        neu = re.sub(r'\$\{?(\w+)\}?', lambda m: werte.get(m.group(1), m.group(0)), teil)
        if neu == teil:
            break
        teil = neu
    return teil


def gestartete_ps1(teil):
    """Die .ps1, die dieser Teilbefehl startet (pwsh -File x.ps1, & x.ps1, . x.ps1, x.ps1), sonst None."""
    t = re.sub(r'^\s*(?:\w+=\S*\s+)*', '', teil)
    m = re.match(r'^(?:\S*[\\/])?(?:pwsh|powershell)(?:\.exe)?\b(.*)$', t, re.I)
    if m:
        if MUTATION == 'pwsh-start-aus':
            f = PS1.search(m.group(1))
            return next(g for g in f.groups() if g) if f else None
        # gestartet ist nur ein Skript hinter -File oder am Anfang einer Anweisung (auch nach & oder .); ein Pfad
        # als Argument, etwa in ParseFile((Resolve-Path 'x.ps1')), ist gelesen, nicht gestartet
        for f in PS1.finditer(m.group(1)):
            vor = m.group(1)[:f.start()].rstrip()
            if re.search(r'(?:^|-File|-f|-Command|-c|[;{|&"\']|(?:^|[\s;{|"\'])\.)$', vor, re.I):
                g = next(g for g in f.groups() if g)
                # ein ganzer Befehlstext in Anführungszeichen ("& ./x.ps1", 'Set-StrictMode -Off; ./x.ps1'): der Pfad
                # ist das Stück nach dem letzten Trenner, ohne & oder . davor
                return re.sub(r'^\.\s+|^&\s*', '', re.split(r'[;|{]\s*', g)[-1].strip())
        return None
    m = re.match(r'^[&.]\s+(.*)$', t) or re.match(r'^(.*)$', t)
    f = PS1.match(m.group(1).strip()) if m else None
    return next(g for g in f.groups() if g) if f else None


def _zerlege(text):
    """[(teilbefehl, vorlauf)]: getrennt an Zeilenende, ;, &&, || und | außerhalb von Anführungszeichen; vorlauf sind
    die Glieder derselben Pipe davor. Bleibt ein Anführungszeichen offen, wird wie früher ohne Rücksicht auf
    Anführungszeichen getrennt, damit ein Apostroph im Text keinen späteren Befehl verschluckt."""
    text = text or ''
    erg, akt, pipe, quote, i = [], [], [], None, 0
    while i < len(text):
        c = text[i]
        if c in '\\`' and i + 1 < len(text) and quote != "'":
            akt.append(text[i:i + 2])
            i += 2
            continue
        if quote:
            akt.append(c)
            if c == quote:
                quote = None
            i += 1
            continue
        if c in '\'"':
            quote = c
            akt.append(c)
            i += 1
            continue
        zwei = text[i:i + 2]
        if c in '\n;' or zwei in ('&&', '||'):
            erg.append((''.join(akt), list(pipe)))
            akt, pipe = [], []
            i += 2 if zwei in ('&&', '||') else 1
            continue
        if c == '|':
            pipe.append(''.join(akt))
            erg.append((''.join(akt), list(pipe[:-1])))
            akt = []
            i += 1
            continue
        akt.append(c)
        i += 1
    erg.append((''.join(akt), list(pipe)))
    if quote or MUTATION == 'quote-split-aus':
        erg, pipe = [], []
        for teil in re.split(r'\n|&&|\|\||;', text):
            glieder = re.split(r'(?<!\|)\|(?!\|)', teil)
            for k, g in enumerate(glieder):
                erg.append((g, glieder[:k]))
    return [(t, v) for t, v in erg if t.strip()]


PY_SKRIPT = re.compile(r'^\s*(?:\S*[\\/])?(?:python3?|py)(?:\.exe)?\s+(?:-[A-Za-z]\s+)*(?!-)\S+\.py\b', re.I)


def gestartete_ps1_alle(teil, tiefe=0):
    """Alle .ps1, die der Teilbefehl startet, auch jede Anweisung im Befehlstext von pwsh -Command \"a.ps1; b.ps1\"."""
    erg = []
    n = gestartete_ps1(teil)
    if n:
        erg.append(n)
    m = re.match(r'^\s*(?:\w+=\S*\s+)*(?:\S*[\\/])?(?:pwsh|powershell)(?:\.exe)?\b.*?\s-(?:Command|c)\s+(["\'])(.*)\1\s*$',
                 teil, re.I | re.S)
    if m and tiefe < 2 and MUTATION != 'command-innen-aus':
        for inner in teilbefehle(m.group(2)):
            for k in gestartete_ps1_alle(inner, tiefe + 1):
                if k not in erg:
                    erg.append(k)
    return erg


def teilbefehle(text):
    return [t for t, _ in _zerlege(text)]


# Here-String, dessen Inhalt nur in eine Datei geschrieben wird (-Content, -Value, Set-Content, Out-File, ...):
# Text, kein Befehl (gemessen 16.12.2026: sync-to-azure-repo.ps1 schreibt „pac solution import“ in eine README)
DATEI_HERESTRING = re.compile(r'^([^\n]*(?:-Content|-Value|Set-Content|Add-Content|Out-File|WriteAllText|'
                              r'Write-\w*File)\b[^\n]*?@([\'"]))[ \t]*\r?\n.*?^\2@', re.I | re.S | re.M)


def ohne_kommentare(text):
    if MUTATION != 'herestring-aus':
        text = DATEI_HERESTRING.sub(lambda m: m.group(0) if herestring_fuehrt_aus(m.group(2), m.group(0)) else
                                    m.group(1) + '\n' + m.group(2) + '@', text)
    # jeder übrige Here-String ist Text, solange das Skript nichts per Invoke-Expression ausführt (Kriterium 9;
    # gemessen 18.12.2026: $ReadmeBody = @'…pac solution import…'@ in Sync-UmlautTriggers.ps1)
    text = ohne_nachrichtentext(text)
    text = re.sub(r'<#.*?#>', '', text, flags=re.S)
    return '\n'.join(re.sub(r'(^|\s)#.*$', r'\1', z) for z in text.split('\n'))


# nach dem Befehlstext dürfen Umleitungen folgen, auch eine Eingabe (< /tmp/x.tar, Stichprobe 1813)
FERN_INNEN = re.compile(r'^\s*' + ('' if MUTATION == 'fern-vorsatz-aus' else
                                     r'(?:(?:timeout|nohup|nice|time)(?:\s+-?\S+)?\s+)?') + r'(?:ssh\b(?:\s+-\S+(?:\s+(?!-)[^\s\'"]+)?)*\s+[^\s\'"-]\S*|(?:ba|z)?sh\s+-c)\s+(["\'])(.*)\1' +
                        (r'(?:\s*\d?>&?\S*)*' if MUTATION == 'fern-umleitung-aus' else
                         r'(?:\s*(?:\d?>&?|<)\s*\S*)*') + r'\s*$', re.S)


def git_und_loeschen(befehl, cwd=None):
    """Anlässe der Git-Historie und des rekursiven Löschens (in jedem Repo, E2)."""
    anl = []
    text = ohne_nachrichtentext(ohne_fremde_heredocs(befehl_normal(befehl)))
    werte = zuweisungen(text)
    ort = cwd or ''
    stapel, schliesst = [], 0  # Orte vor einem cd in einer Unterschale ( … ), wiederhergestellt an ihrer Klammer
    for t, vorlauf in _zerlege(text):
        while schliesst > 0 and stapel and MUTATION != 'unterschale-aus':
            ort, schliesst = stapel.pop(), schliesst - 1
        ohne_ersetzung = re.sub(r'\$\((?:[^()]|\([^()]*\))*\)', '', t)
        if MUTATION != 'klammer-zitat-aus':
            ohne_ersetzung = re.sub(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'', '', ohne_ersetzung)
        schliesst = max(ohne_ersetzung.count(')') - ohne_ersetzung.count('('), 0)
        if LESER.match(t):
            continue
        if re.match(r'^\s*\(\s*(?:cd|pushd|Set-Location|Push-Location)\b', t, re.I):
            stapel.append(ort)
        fern = FERN_INNEN.match(t)
        if fern and MUTATION != 'fern-innen-aus':
            # ssh host 'cd /tmp/x && rm -rf y', bash -c "...": der Befehlstext wird für sich ausgewertet
            # in doppelten Anführungszeichen setzt die Shell die eigenen Variablen schon vor dem Senden ein
            innen = setze_ein(fern.group(2), werte) if fern.group(1) == '"' and MUTATION != 'fern-werte-aus' \
                else fern.group(2)
            anl += [a for a in git_und_loeschen(innen) if a not in anl]
            continue
        t_roh = t
        t = setze_ein(t, werte)
        # auch in einer Unterschale oder einem Block: (cd "$WT" && git …), Stichprobe 1814
        vor = r'^\s*' if MUTATION == 'cd-klammer-aus' else r'^\s*[({]?\s*'
        cd = re.match(vor + r'(?:cd|Set-Location|pushd|Push-Location)\s+["\']?([^"\';&|]+?)["\']?\s*$', t, re.I)
        if not cd and MUTATION != 'cd-anfuehrung-aus':
            # Ziel mit Anführungszeichen im Wert (cd "$(cygpath -u "$TEMP")/x" nach Einsetzen einer Variablen)
            cd = re.match(vor + r'(?:cd|Set-Location|pushd|Push-Location)\s+(.+?)\s*$', t, re.I | re.S)
        if cd:
            ziel = cd.group(1).strip().strip('"\'')
            # relativer Wechsel bleibt unter dem bisherigen Ort (cd scratchpad; cd inspektor2), Stichprobe 1812
            if '..' in re.split(r'[\\/]', ziel):
                # ein Schritt nach oben kann den Temp-Ort verlassen: nur ein fester Pfad ohne Variable wird
                # normalisiert (cd /tmp/s/n2 … cd ..), sonst ist der Ort unbekannt und im Zweifel gesperrt
                fest = ort and not re.search(r'[$%`]', ort + ziel) and MUTATION != 'cd-hoch-fest-aus'
                ort = posixpath.normpath(ziel.replace('\\', '/') if re.match(r'^(?:/|[A-Za-z]:)', ziel) else
                                         ort.replace('\\', '/').rstrip('/') + '/' + ziel.replace('\\', '/')) if fest else ''
            elif ort and MUTATION != 'cd-relativ-aus' and not re.match(r'^(?:[/\\~$%]|[A-Za-z]:)', ziel):
                ort = ort.rstrip('/\\') + '/' + ziel
            else:
                ort = ziel
            continue
        # git -C <wort>: ein Wort samt Befehlsersetzung ($(cygpath -m "$LOCALAPPDATA/Temp/…")/wt, Stichprobe 1813)
        gc = re.search(r'\bgit\s+-C\s+["\']?([^"\'\s]+)', t) if MUTATION == 'git-c-wort-aus' else re.search(
            r'\bgit\s+-C\s+((?:\$\((?:[^()]|\([^()]*\))*\)|"[^"]*"|\'[^\']*\'|[^\s"\'])+)', t)
        # Die Temp-Ausnahme des Arbeitsverzeichnisses gilt nur für Git (Wegwerf-Repos); Löschziele werden unten
        # einzeln beurteilt (Codex-Schlussprüfung Paket 1, Befund 2)
        temp_ort = bool(TEMPORAER.search(ort or ''))
        if temp_ort and MUTATION == 'temp-ort-loescht-mit':
            continue
        if not (TEMPORAER.search(gc.group(1) if gc else ort) and MUTATION != 'temp-ort-aus'):
            for m, n in GIT_HISTORIE:
                if re.search(m, t):
                    anl.append(n)
            r = GIT_RESTORE.search(t)
            if r and '--staged' not in r.group(1) and '-S' not in r.group(1).split() and MUTATION != 'restore-aus':
                anl.append('git restore ohne --staged')
        lm = LOESCHEN.search(t)
        ohne_ziel = lm and not re.sub(r'(?:^|\s)-\w+(?::\S+)?', ' ', re.sub(
            r'(?:^|\s)-(?:ErrorAction|WarningAction|InformationAction|ErrorVariable|Filter|Include|Exclude)\s+\S+', ' ',
            lm.group(1) or '', flags=re.I)).strip(' })\t')
        if lm and ohne_ziel and vorlauf and MUTATION != 'pipe-temp-aus' and quelle_temporaer(vorlauf, werte, temp_ort):
            continue  # Get-ChildItem $env:TEMP ... | Remove-Item -Recurse: das Ziel kommt aus dem Temp-Ort
        # Jedes Ziel für sich: ein Temp-Ziel nimmt ein Nachbarziel nicht mit (Codex-Schlussprüfung Paket 1, Befund 3);
        # der Rest des Teilbefehls zählt mit, weil ein eingesetzter Wert ; | & enthalten kann
        if lm and not ERZEUGT.search(lm.group(1) or '') and not alle_ziele_temporaer(_loesch_rest(t_roh, t, lm), temp_ort, werte):
            anl.append('rekursives Löschen außerhalb des Temp-Ordners')
    return anl


# samt den Kurzformen -EA, -WA, -IA, -EV (Stichprobe 1814: Remove-Item … $dir -EA SilentlyContinue)
LOESCH_WERTPARAM = re.compile(r'(?:^|\s)-(?:ErrorAction|WarningAction|InformationAction|ErrorVariable|Filter|Include|'
                              r'Exclude' + ('' if MUTATION == 'ea-alias-aus' else '|EA|WA|IA|EV') + r')\s+\S+', re.I)


def _loesch_rest(t_roh, t, lm):
    """Rest des Teilbefehls ab den Löschzielen, ungeschmälert vor dem Einsetzen der Variablen (die Ziele werden
    einzeln eingesetzt, damit ein Wert mit Leerzeichen wie `Join-Path $env:TEMP x` ein Ziel bleibt)."""
    lr = LOESCHEN.search(t_roh)
    if lr and MUTATION != 'remove-item-ziele-aus':
        # Remove-Item nennt seine Ziele oft vor -Recurse ("$sp\x" -Recurse): alles nach dem Befehlsnamen zählt
        ri = re.match(r'Remove-Item\b', t_roh[lr.start():], re.I)
        if ri:
            return t_roh[lr.start() + ri.end():]
    return t_roh[lr.start(1):] if lr else t[lm.start(1):]


# Optionen, deren Wert kein Ort ist: PowerShell ohne Rücksicht auf die Schreibweise (-Path und -LiteralPath sind Orte),
# find nur in einem Teilstück, das mit find beginnt, und nur klein geschrieben (Abnahme Runde 4: -path traf -Path)
PS_WERTOPTION = re.compile(r'^-(?:Filter|Include|Exclude|Depth|Attributes)$', re.I)
FIND_WERTOPTION = re.compile(r'^-(?:name|iname|type|maxdepth|mindepth|mtime|mmin|newer|size|regex|iregex|path|ipath|'
                             r'perm|user|group)$')


def ist_wertoption(vor, seg):
    if PS_WERTOPTION.match(vor):
        return True
    if MUTATION == 'find-option-aus':
        return bool(re.match(FIND_WERTOPTION.pattern, vor, re.I))
    return bool(FIND_WERTOPTION.match(vor)) and bool(re.match(r'^\s*(?:\S*/)?find\b', seg))


def quelle_temporaer(vorlauf, werte, temp_ort=False):
    """Get-ChildItem $env:TEMP\\x, C:\\daten | Remove-Item: jeder Pfad der Quelle muss temporär sein, ein Temp-Treffer
    nimmt die übrigen nicht mit (Abnahme Runde 2, Fund 3). Ein Wort ohne Pfadzeichen (-Filter-Wert, Muster von find)
    ist kein Ort."""
    text = setze_ein(' | '.join(vorlauf), werte)
    if MUTATION == 'quelle-einzeln-aus':
        return bool(TEMPORAER.search(text))
    if not TEMPORAER.search(text):
        return False
    gewertet = 0
    for seg in vorlauf:
        e = setze_ein(seg, werte)
        # Kommas bleiben eigene Wörter: -Include *.tmp, $env:TEMP ist eine Werteliste der Option (Abnahme Runde 4)
        worte = re.findall(r',|(?:\$\((?:[^()]|\([^()]*\))*\)|"[^"]*"|\'[^\']*\'|[^\s,"\'])+', e)[1:]
        erwarte_wert = letzter_wert = False
        for w in worte:
            if w == ',':
                erwarte_wert = letzter_wert
                continue
            w = w.replace('"', '').replace("'", '')
            if erwarte_wert:
                erwarte_wert, letzter_wert = False, True
                continue
            letzter_wert = False
            if w.startswith('-'):
                erwarte_wert = ist_wertoption(w, seg)
                continue
            gewertet += 1
            if not re.search(r'[\\/$%~:]', w):
                # relativer Ort (Get-ChildItem daten, $env:TEMP\\x): temporär nur im Temp-Arbeitsverzeichnis
                if temp_ort or MUTATION == 'quelle-relativ-aus':
                    continue
                return False
            if re.search(r'(?:^|[\\/])\.\.(?:[\\/]|$)', w) or not TEMPORAER.search(w):
                return False
    # ohne ein gewertetes Ortswort trägt nur ein Optionswert den Temp-Text (-Exclude $env:TEMP): kein Beleg
    return gewertet > 0 or MUTATION == 'quelle-ort-aus'


def alle_ziele_temporaer(rest, temp_ort=False, werte=None):
    """True nur, wenn jedes Löschziel im Rest des Teilbefehls eindeutig temporär ist: Temp-Merkmal im Ziel selbst,
    ein Build-Ordner, oder ein relativer Pfad bei einem Arbeitsverzeichnis im Temp-Ort. Ohne erkennbares Ziel False."""
    if MUTATION == 'ziele-einzeln-aus':
        return bool(TEMPORAER.search(setze_ein(rest, werte) if werte else rest))
    ohne = LOESCH_WERTPARAM.sub(' ', rest)
    ziele = []
    # ein Shell-Wort ist eine zusammenhängende Folge gequoteter und ungequoteter Teile ("$T"/p-* ist ein Ziel)
    # eine Befehlsersetzung $( … ) gehört samt Leerzeichen zum Wort (/tmp/k-$(date +%s), Stichprobe 1813)
    wort = r'(?:"[^"]*"|\'[^\']*\'|[^\s,"\'])+' if MUTATION == 'ersetzung-ziel-aus' else \
        r'(?:\$\((?:[^()]|\([^()]*\))*\)|"[^"]*"|\'[^\']*\'|[^\s,"\'])+'
    for tok in re.findall(wort, ohne):
        tok = tok.replace('"', '').replace("'", '').strip(' })(\t')
        if not tok or re.match(r'^-\w+(?::\S*)?$', tok) or tok in ('2>&1', '>', '>>', '2>'):
            continue
        ziele.append(tok)
    if not ziele:
        return False
    for z in ziele:
        e = setze_ein(z, werte) if werte else z
        if re.search(r'(?:^|[\\/])\.\.(?:[\\/]|$)', e) and MUTATION != 'ziel-hoch-aus':
            return False  # /tmp/../daten verlässt den Temp-Ort
        if TEMPORAER.search(e) or ERZEUGT.search(e):
            continue
        absolut = re.match(r'^(?:[A-Za-z]:|[\\/]|~|\$HOME\b|\$env:USERPROFILE|\$PWD\b|\$\(pwd\)|\.\.)', e, re.I)
        unaufgeloest = re.search(r'[$%`]', e) and MUTATION != 'unaufgeloest-aus'
        if temp_ort and not absolut and not unaufgeloest and MUTATION != 'temp-ort-loeschen-aus':
            continue
        return False
    return True


def grunderkennung(befehl, cwd=None, wurzel=None):
    """Anlässe (leere Liste: kein Eingriff) ohne Innoform-Serverbezug, dazu Git-Historie und Löschen."""
    anl = git_und_loeschen(befehl, cwd)
    bef = ohne_nachrichtentext(ohne_fremde_heredocs(befehl_normal(befehl)))
    aktive = [t for t in teilbefehle(bef) if not LESER.match(t)]
    if MUTATION != 'py-argument-aus':
        # python skript.py "Text": Argumente in Anführungszeichen sind Daten des Skripts, kein Befehl
        aktive = [re.sub(r'"[^"]*"|\'[^\']*\'', '""', t) if PY_SKRIPT.match(t) else t for t in aktive]
    inhalte = ['\n'.join(aktive)]
    for t, n in [(t, n) for t in aktive for n in (gestartete_ps1_alle(t) or [None])]:
        if MUTATION == 'gestartet-aus':
            n = None
        if MUTATION == 'gestartet-aus':
            for nn, pp in ps1_aus(t, cwd, wurzel).items():
                if pp:
                    inhalte.append(ohne_kommentare(lies_text(pp)))
            continue
        if not n:
            continue
        kand = [n] if os.path.isabs(n) else [os.path.join(b, n) for b in alle_skriptorte(befehl, cwd, wurzel)]
        # jede gefundene Fassung lesen: ein gleichnamiges Skript im Arbeitsverzeichnis verdeckt nicht das im
        # Ziel eines cd (sichere Seite der Erkennung)
        for p in [k for k in kand if os.path.isfile(k)]:
            try:
                inhalt = ohne_kommentare(lies_text(p))
            except OSError:
                continue
            if not leselauf(inhalt, t):
                inhalte.append(inhalt)
    for inhalt in inhalte:
        for m, n in BETRIEB:
            if re.search(m, inhalt, 0 if n == 'AD schreibend' else re.I) and n not in anl:
                anl.append(n)
        if SQL_WERKZEUG.search(inhalt) and SQL_SCHREIBEND.search(inhalt) and 'SQL schreibend' not in anl:
            anl.append('SQL schreibend')
        if web_schreibend(inhalt):
            if 'Web-API schreibend' not in anl:
                anl.append('Web-API schreibend')
    return sorted(set(anl), key=anl.index)


def ueberstimmung_gueltig(wurzel, kennung):
    """Eine Überstimmung gilt nur, wenn ihr Beleg vorliegt und der Wortlaut samt Einwand unverändert ist: Datei
    und Neuerzeugung tragen den bei der Belegprüfung gespeicherten SHA256 (Vorlagenprüfung Runde 4)."""
    vp = vorgang_pfad(wurzel, kennung)
    try:
        u = lies_json(os.path.join(vp, 'ueberstimmung.json'))
    except (OSError, ValueError):
        return False
    if MUTATION == 'ueberstimmung-bindung-aus':
        return True
    try:
        datei = open(os.path.join(vp, 'wortlaut-ueberstimmung.txt'), 'rb').read()
        neu = wortlaut_ueberstimmung(wurzel, kennung).encode('utf-8')
    except (OSError, ValueError, KeyError):
        return False
    return bool(u.get('beleg')) and sha_bytes(datei) == u.get('wortlaut_sha256') == sha_bytes(neu) \
        and beleg_eingeloest(u.get('beleg'), datei.decode('utf-8'))


def beleg_eingeloest(beleg, wortlaut):
    """Liest den Sprachbeleg einer Überstimmung nach, ohne ihn zu verbrauchen (Abnahme Runde 1, Befund 1a): Auftrag
    im Freigabeordner angenommen mit Freigabebeleg, unverändert, Art aktion, Wortlaut gleich, Protokollzeile
    `freigabe:ausgefuehrt` mit Kennung und Prüfsumme, und von `ueberstimmen` genau einmal verbraucht. Jede Störung
    heißt: nicht belegt."""
    if MUTATION == 'ueberstimmung-beleg-aus':
        return True
    try:
        import sys
        p = os.path.join(claudecode_klon(), 'werkzeuge', 'sprachzugang')
        if p not in sys.path:
            sys.path.insert(0, p)
        import freigabe as fg
        k = (beleg or '').strip().lower()
        if not fg.KENNUNG.fullmatch(k):
            return False
        f = fg.finde(k)
        if f is None or f[0] != 'angenommen':
            return False
        g = fg.unveraendert(f[1])
        if g is None:
            return False
        daten = g[0]
        if daten.get('art') != 'aktion' or daten.get('text') != wortlaut.replace('\r\n', '\n'):
            return False
        erg = json.loads((fg._lesen(f[1] / 'ergebnis.json', 'Ergebnis lesen', k) or b'').decode('utf-8'))
        if erg.get('zustand') != 'angenommen' or erg.get('detail') != fg.BELEG_DETAIL:
            return False
        if not fg.verbrauch(k).exists():
            return False
        log = os.environ.get('SPRACHZUGANG_LOG') or str(fg.WURZEL.parent / 'werkzeuge.log')
        marke, summe = '"kennung": "%s"' % k, '"summe": "%s"' % daten['pruefsumme'][:16]
        with open(log, encoding='utf-8', errors='replace') as fh:
            return any(' freigabe:ausgefuehrt ' in z and marke in z and summe in z for z in fh)
    except Exception:  # noqa: BLE001 - nicht feststellbar heißt nicht belegt
        return False


def wortlaut_ueberstimmung(wurzel, kennung):
    vp, ein = lade_vorgang(wurzel, kennung)
    urteil = lies_text(os.path.join(vp, 'urteil-auftragspruefer.md'))
    einwand = lies_text(os.path.join(vp, 'einwand.md'))
    return '\n'.join(['Art: Überstimmung', 'Auftragsprüfung: %s' % kennung,
                      'Gegenstand: %s' % ', '.join(ein['gegenstaende']),
                      'Jürgen überstimmt das Urteil des Auftragsprüfers für diesen Gegenstand.', '',
                      'Urteil:', urteil.rstrip('\n'), '', 'Einwand:', einwand.rstrip('\n')]) + '\n'


STICHWORT = re.compile(r'push --force|reset --hard|Remove-Item|rm -rf|\bDROP\b|\bTRUNCATE\b')
ART_FREI = ('Art: Text an Dritte', 'Art: Zahlung', 'Art: Vertrag', 'Art: PR', 'Art: Formular')
ART_PFLICHT = ('Art: Betriebseingriff', 'Art: Git-Historie', 'Art: Löschen')


def freigabe_grund(pfad, text, cwd=None, wurzel=None):
    """4.2 und 5: None, wenn ein Wortlaut für `aktion` und `beleg-pruefen` zulässig ist, sonst der Grund."""
    erste = text.replace('\r\n', '\n').split('\n', 1)[0].strip()
    if erste in ART_FREI:
        # dieselbe repoabhängige Erkennung wie am Befehl, in beiden Lesarten (Abnahme Runde 1, Codex 5)
        erkannt = grunderkennung(text, cwd, wurzel) if MUTATION == 'freigabe-erkennung-aus' else (
            erkennung('Bash', text, cwd, wurzel) or erkennung('PowerShell', text, cwd, wurzel))
        if (MUTATION != 'stichwort-aus' and STICHWORT.search(text)) or erkannt:
            return 'Der Wortlaut mit %s enthält Merkmale eines Eingriffs.' % erste
        return None
    teile = norm(pfad).split('/')
    if ORDNER not in teile and MUTATION != 'vorgang-aus':
        return 'Der Wortlaut (%s) liegt nicht in einem Vorgang unter .auftragspruefung.' % (erste or 'ohne Art:')
    i = teile.index(ORDNER) + 1 if ORDNER in teile else len(teile)
    kennung = teile[i] if i < len(teile) else ''
    vw = git_wurzel(os.path.dirname(pfad)) or wurzel
    if erste == 'Art: Überstimmung':
        try:
            soll = wortlaut_ueberstimmung(vw, kennung)
        except (OSError, ValueError, KeyError) as exc:
            return 'Überstimmung nicht neu erzeugbar (%s).' % exc
        if teile[-1] != 'wortlaut-ueberstimmung.txt' or text != soll:
            return 'Der Überstimmungs-Wortlaut weicht von der Neuerzeugung ab.'
        return None
    if erste not in ART_PFLICHT and MUTATION != 'art-aus':
        return 'Wortlaut ohne gültige Art:-Zeile.'
    if teile[-1] != 'wortlaut.txt':
        return 'Für %s gilt nur wortlaut.txt des Vorgangs.' % erste
    code, gruende = pruefen(vw, kennung, fuer='freigabe', wortlaut=text)
    if code == 0:
        return None
    return ('nicht feststellbar: ' if code == 3 else 'Auftragsprüfung %s ungültig: ' % kennung) + '; '.join(gruende) + '.'


INNOFORM_HOOK = os.path.join('.claude', 'hooks', 'lade-pruefregel-betriebseingriff.py')


def innoform_erkenne(wurzel):
    import importlib.util
    p = os.path.join(wurzel, INNOFORM_HOOK) if wurzel else None
    if not p or not os.path.isfile(p):
        return None
    spec = importlib.util.spec_from_file_location('lade_pruefregel_betriebseingriff', p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.erkenne


def erkennung(tool, befehl, cwd, wurzel):
    """4.4: Innoform-Erkenner unverändert, wenn im Repo, sonst Grunderkennung; in jedem Repo Git-Historie und Löschen."""
    erkenne = innoform_erkenne(wurzel) if MUTATION != 'innoform-aus' else None
    if erkenne is not None:
        anl = list(erkenne('PowerShell' if tool == 'PowerShell' else 'Bash', befehl, cwd, wurzel) or [])
        if MUTATION != 'gitloeschen-aus':
            anl += [a for a in git_und_loeschen(befehl, cwd) if a not in anl]
        return anl
    anl = grunderkennung(befehl, cwd, wurzel)
    if MUTATION == 'gitloeschen-aus':
        anl = [a for a in anl if a not in git_und_loeschen(befehl, cwd)]
    return anl

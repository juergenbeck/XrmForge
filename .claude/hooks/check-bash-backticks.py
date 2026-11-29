#!/usr/bin/env python3
"""PreToolUse (Bash): blockt Backticks, die eine Shell als Befehlssubstitution ausführen würde.

**Das Problem.** Im Bash-Werkzeug ist jeder Backtick-Abschnitt innerhalb doppelter
Anführungszeichen eine Befehlssubstitution. Schreibt eine Sitzung Markdown mit Inline-Code in
einen Einzeiler wie `python -c "..."` oder `echo "..."`, führt die Shell den Inline-Code als
Befehl aus. Am 21.11.2026 startete so ein PROD-Schreibwerkzeug ohne Freigabe (in einem
Kundenrepo), am 23.11.2026 wiederholte sich das Muster trotz Memory-Notiz
(ADR-2026-11-23-174719 im Repo claudecode).

**Regel 1, äußere Shell.** Ein kleiner Shell-Scanner verfolgt die Kontexte ungequotet, einfach
gequotet, `$'...'`, doppelt gequotet, `$(...)`, `${...}`, Arithmetik (`$((...))`, `((...))`,
`$[...]`, Array-Index, Offset und Länge eines Ausschnitts), Zuweisungs-Index, `case`,
Kommentar und Heredoc. Er blockt jeden nicht
maskierten Backtick, der nicht nachweislich in einem wörtlichen Bereich steht. Wörtlich sind
einfach gequotete Strings, `$'...'`, der Körper eines Heredocs mit gequotetem Delimiter und
Kommentare. Wo der Scanner unsicher ist, prüft er in der sperrenden Richtung: ein gequoteter
Heredoc ohne gefundenen Abschluss oder mit `$(`, `${`, `$[` im Delimiter wird wie ein
ungequoteter geprüft; in Arithmetik quotet ein Hochkomma nichts (Bash paart es nur beim Suchen
des Schlusses). Eine Form, die er gar nicht kennt, kann er dagegen falsch als wörtlich lesen und
durchlassen; so verfehlte die Fassung nach Runde 6 ein Hochkomma in `$((...))` und Delimiter wie
`<<$(x)`, die nach Runde 7 Ausschnitt-Operanden wie `${X:'...'}` (ADR, Nachträge 7 und 8). Auch die
ungequotete Altform (Befehl zwischen zwei Backticks ohne Anführungszeichen) wird geblockt.

**Regel 2, zweite Shell, bewusst ohne Deutung.** Nennt ein einfacher Befehl irgendwo `bash`,
`sh`, `zsh`, `dash`, `ksh`, `ssh` oder `eval` (Name nach Quote-Entfernung, gleich ob als
Befehl, Pfad oder Datenwort), dann blockt jeder Backtick in seinen Wörtern, auch einfach
gequotet, ANSI-C-kodiert oder maskiert, und jeder Backtick im Körper seiner Heredocs. Was die
zweite Shell daraus macht, wird nicht nachgebildet: Jede Nachbildung von Optionen, Umleitungen,
Argumentverkettung und Quote-Ebenen hat sich in drei Prüfrunden als lückenhaft erwiesen. Ein
Heredoc an einen Befehl, der zugleich `powershell` oder `pwsh` nennt, bleibt wörtlich (der
dokumentierte Weg für PowerShell über ssh).

**Regel 3, zweite Auswertung eines Index.** `unset`, `let`, `test`, `[`, `[[`, `printf -v`,
`read`, `mapfile`, `readarray`, `wait -p` und die Deklarationsbefehle werten einen Variablennamen samt Index
aus einem Argument ein zweites Mal aus; ein Backtick im Index läuft dann auch aus einem einfach
gequoteten Argument (`unset 'a[...]'`). Ist eines davon der Befehlsname, blockt jedes Wort mit
Backtick hinter einem `[`.

Mechanismus: permissionDecision "deny" per JSON auf stdout, Exit 0. Fail-open: jeder Fehler,
kein stdin, kaputtes JSON, anderes Werkzeug -> Exit 0 ohne Entscheidung.

Selbstprobe: `python check-bash-backticks.py --selbstprobe`; Exit 0 bestanden, 1 Befund in einem
Fall, 2 null Treffer über alle Positivfälle (Erkennung wirkungslos).
"""
import json
import os
import re
import sys

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

_BEFEHLSTRENNER = ';&|()'
_ZWEITE_SHELL = {'bash', 'sh', 'zsh', 'dash', 'ksh', 'ssh', 'eval'}
_POWERSHELL = {'powershell', 'pwsh'}
_BEFEHLSPOSITION = {'then', 'do', 'else', 'elif', 'if', 'while', 'until', '!', '{', 'time'}
# Deklarationsbefehle: ihre Argumente liest Bash als Zuweisungen (Index arithmetisch).
_DEKLARATION = {'declare', 'typeset', 'local', 'export', 'readonly'}
# Builtins, die einen Variablennamen samt Index aus einem Argument ein zweites Mal auswerten:
# Ein Backtick im Index führt Bash dann aus, auch wenn das Argument einfach gequotet ist.
_INDEX_AUSWERTEND = _DEKLARATION | {'unset', 'let', 'test', '[', '[[', 'printf', 'read',
                                    'mapfile', 'readarray', 'wait'}
_INDEX_MIT_BACKTICK = re.compile(r'\[[^\]]*`')
_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\Z')
_VERBUND = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\+?=\Z')
_ZUWEISUNG = re.compile(r'[A-Za-z_][A-Za-z0-9_]*(\[.*\])?\+?=', re.S)
# In doppelten Anführungszeichen entfernt Bash den Backslash nur vor diesen Zeichen.
_DQ_MASKE = re.compile(r'\\([\\"`$])')
_ANSI_EINFACH = {'n': '\n', 't': '\t', 'r': '\r', 'a': '\a', 'b': '\b', 'e': '\x1b', 'E': '\x1b',
                 'f': '\f', 'v': '\v', '\\': '\\', "'": "'", '"': '"', '?': '?'}


def _befehlsname(wort):
    name = wort.replace('\\', '/').rsplit('/', 1)[-1].lower()
    return name[:-4] if name.endswith('.exe') else name


def _fortgesetzt(zeile):
    """True, wenn die Zeile mit einem selbst nicht maskierten Backslash endet."""
    # Kein Entfernen eines Wagenrücklaufs: Bash vergleicht die Zeichen, die es erhält.
    return (len(zeile) - len(zeile.rstrip('\\'))) % 2 == 1


def _ansi_dekodiere(text):
    """Dekodiert den Inhalt von $'...' nach den Bash-Regeln (Escape-Sequenzen)."""
    aus = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c != '\\' or i + 1 >= n:
            aus.append(c)
            i += 1
            continue
        d = text[i + 1]
        try:
            if d in _ANSI_EINFACH:
                aus.append(_ANSI_EINFACH[d])
                i += 2
            elif d == 'x':
                m = re.match(r'[0-9A-Fa-f]{1,2}', text[i + 2:])
                aus.append(chr(int(m.group(), 16)) if m else '\\x')
                i += 2 + (len(m.group()) if m else 0)
            elif d in '01234567':
                m = re.match(r'[0-7]{1,3}', text[i + 1:])
                aus.append(chr(int(m.group(), 8)))
                i += 1 + len(m.group())
            elif d in 'uU':
                m = re.match(r'[0-9A-Fa-f]{1,%d}' % (4 if d == 'u' else 8), text[i + 2:])
                aus.append(chr(int(m.group(), 16)) if m else '\\' + d)
                i += 2 + (len(m.group()) if m else 0)
            elif d == 'c' and i + 2 < n:
                aus.append(chr(ord(text[i + 2]) & 0x1f))
                i += 3
            else:
                aus.append('\\' + d)
                i += 2
        except (ValueError, OverflowError):
            aus.append('\\' + d)
            i += 2
    return ''.join(aus)


class _Befehl:
    """Ein einfacher Befehl: seine Namen und die Stellen mit außen wörtlichem Backtick."""

    def __init__(self):
        self.namen = set()
        self.name = None  # Befehlsname (erstes Wort, das keine Zuweisung ist)
        self.powershell = False
        self.stellen = []  # (start, ende) im Rohtext

    def zweite_shell(self):
        return bool(self.namen & _ZWEITE_SHELL)

    def liest_skript_von_stdin(self):
        return self.zweite_shell() and not self.powershell and not (self.namen & _POWERSHELL)


class _Scanner:
    """Zerlegt einen Bash-Befehl und sammelt jeden ausführbaren Backtick-Abschnitt."""

    def __init__(self, text):
        self.t = text
        self.n = len(text)
        self.treffer = []

    def lauf(self):
        self.befehl(0, None)
        return self.treffer

    def _at(self, i):
        return self.t[i] if 0 <= i < self.n else ''

    def _merke(self, art, start, ende):
        ausschnitt = self.t[start:ende].replace('\n', ' ')
        if len(ausschnitt) > 90:
            ausschnitt = ausschnitt[:87] + '...'
        self.treffer.append((art, ausschnitt))

    def _backtick(self, i, art):
        """i zeigt auf einen öffnenden Backtick. Merkt den Abschnitt, gibt die Position dahinter."""
        k = i + 1
        while k < self.n:
            c = self.t[k]
            if c == '\\':
                k += 2
                continue
            if c == '`':
                self._merke(art, i, k + 1)
                return k + 1
            k += 1
        zeilenende = self.t.find('\n', i)
        self._merke(art, i, self.n if zeilenende == -1 else zeilenende)
        return self.n

    def _einfach(self, i):
        ende = self.t.find("'", i)
        return self.n if ende == -1 else ende + 1

    def _ansi(self, i):
        while i < self.n:
            c = self.t[i]
            if c == '\\':
                i += 2
                continue
            if c == "'":
                return i + 1
            i += 1
        return self.n

    def _arith(self, i, schluss='))'):
        """Arithmetischer Kontext: i zeigt hinter '$((' oder '((' (schluss '))') oder hinter
        '$[' beziehungsweise dem '[' eines Array-Index (schluss ']'). Endet hinter dem Schluss.

        Bash wertet den Inhalt wie in doppelten Anführungszeichen aus: Ein Hochkomma quotet
        nichts, auch nicht in enthaltenen ${...}, und $'...' ist kein ANSI-C-String. Beim Suchen
        des Schlusses paart Bash die Hochkommas aber: Eine Schlussmarke zwischen zwei
        Hochkommas schließt nicht. Darin wird nur nach Backticks gesucht; $(, ${, $[ und "
        starten dort keinen eigenen Leser, der über den Schluss hinauslesen könnte.
        """
        tiefe = 0
        hochkomma = False  # zwischen zwei Hochkommas: Schlussmarken und Klammern zählen nicht
        while i < self.n:
            c = self.t[i]
            nach = self._at(i + 1)
            if c == "'":
                hochkomma = not hochkomma
                i += 1
                continue
            if hochkomma:
                i = self._backtick(i, 'ungequotet') if c == '`' else i + 1
                continue
            if c == '\\':
                i += 2
                continue
            if c == '$' and self.t[i + 1:i + 3] == '((':
                i = self._arith(i + 3)
                continue
            if c == '$' and nach == '[':
                i = self._arith(i + 2, ']')
                continue
            if c == '$' and nach == '(':
                i = self.befehl(i + 2, ')')
                continue
            if c == '$' and nach == '{':
                i = self._param(i + 2, 'arith')
                continue
            if c == '"':
                i = self.doppelt(i + 1)
                continue
            if c == '`':
                i = self._backtick(i, 'ungequotet')
                continue
            if schluss == ']':
                if c == '[':
                    tiefe += 1
                elif c == ']':
                    if tiefe == 0:
                        return i + 1
                    tiefe -= 1
            elif c == '(':
                tiefe += 1
            elif c == ')':
                if tiefe == 0 and nach == ')':
                    return i + 2
                if tiefe > 0:
                    tiefe -= 1
            i += 1
        return self.n

    def _param(self, i, modus):
        """i zeigt hinter '${'. Endet hinter der schließenden Klammer.

        modus ist 'ungequotet', 'doppelt' oder 'arith' (das ${...} steht in einem
        arithmetischen Kontext). Nur ungequotet ist ein Hochkomma ein Quote und $'...' ein
        ANSI-C-String; sonst ist das Hochkomma ein Zeichen. Ein Array-Index direkt hinter dem
        Namen (${a[...]}) ist arithmetischer Kontext, ebenso Offset und Länge eines Ausschnitts
        (${X:1:2}, ${a[@]:1}): ein ':' direkt hinter dem Namen, dem kein '-', '=', '?' oder '+'
        folgt. Im Modus arith paart Bash die Hochkommas beim Suchen der Klammer.
        """
        kopf = True  # noch im Namen: nur dort beginnt '[' einen Index
        operator = False  # nächstes Zeichen ist das erste hinter Name und Index
        hochkomma = False
        while i < self.n:
            c = self.t[i]
            nach = self._at(i + 1)
            if kopf and c == '[':
                kopf = False
                operator = True
                i = self._arith(i + 1, ']')
                continue
            if kopf and not (c.isalnum() or c in '_#!@*'):
                kopf = False
                operator = True
            if operator:
                operator = False
                if c == ':' and nach not in '-=?+':
                    modus = 'arith'
            if modus == 'arith' and c == "'":
                hochkomma = not hochkomma
                i += 1
                continue
            if c == '\\' and not hochkomma:
                i += 2
                continue
            if hochkomma:
                # Nur Backticks prüfen, keinen eigenen Leser starten (siehe _arith).
                i = self._backtick(i, 'ungequotet') if c == '`' else i + 1
                continue
            if c == '}':
                return i + 1
            if c == '"':
                i = self.doppelt(i + 1)
                continue
            if c == '$' and nach == "'" and modus == 'ungequotet':
                i = self._ansi(i + 2)  # ANSI-C mit maskiertem Hochkomma
                continue
            if c == "'":
                # In doppelten Anführungszeichen und in Arithmetik ist das Hochkomma hier ein
                # Zeichen; es als Quote zu lesen würde einen Backtick verstecken.
                i = self._einfach(i + 1) if modus == 'ungequotet' else i + 1
                continue
            if c == '$' and self.t[i + 1:i + 3] == '((':
                i = self._arith(i + 3)
                continue
            if c == '$' and nach == '[':
                i = self._arith(i + 2, ']')
                continue
            if c == '$' and nach == '(':
                i = self.befehl(i + 2, ')')
                continue
            if c == '$' and nach == '{':
                i = self._param(i + 2, modus)
                continue
            if c == '`':
                i = self._backtick(i, 'doppelt' if modus == 'doppelt' else 'ungequotet')
                continue
            i += 1
        return self.n

    def _heredoc_kopf(self, i, wartend, tiefe, befehl):
        """i zeigt hinter '<<'. Liest optional '-' und das Delimiter-Wort, merkt den Heredoc.

        tiefe ist die Klammertiefe beim Operator; der Körper beginnt erst nach einem Zeilenende
        auf derselben oder einer äußeren Tiefe. befehl ist der einfache Befehl, zu dem der
        Heredoc gehört; ob er eine zweite Shell nennt, steht erst nach der ganzen Kopfzeile fest.
        """
        tabs = False
        if self._at(i) == '-':
            tabs = True
            i += 1
        while i < self.n and self.t[i] in ' \t':
            i += 1
        wort = []
        gequotet = False
        # Enthält das Wort $(...), ${...} oder $[...], schneidet Bash es anders als ein
        # einfacher Leser; der Delimiter gilt dann als nicht gefunden (Körper bis zum Ende
        # ungequotet geprüft).
        unsicher = False
        while i < self.n and self.t[i] not in ' \t\n<>' + _BEFEHLSTRENNER:
            c = self.t[i]
            if c == '$' and self._at(i + 1) in ('(', '{', '['):
                unsicher = True
                if self.t[i + 1:i + 3] == '((':
                    ende = self._arith(i + 3)
                elif self._at(i + 1) == '(':
                    ende = self.befehl(i + 2, ')')
                elif self._at(i + 1) == '{':
                    ende = self._param(i + 2, 'ungequotet')
                else:
                    ende = self._arith(i + 2, ']')
                wort.append(self.t[i:ende])
                i = ende
                continue
            if c == '$' and self._at(i + 1) == "'":
                gequotet = True
                ende = self._ansi(i + 2)
                wort.append(_ansi_dekodiere(self.t[i + 2:ende - 1]))
                i = ende
                continue
            if c == '$' and self._at(i + 1) == '"':
                i += 1
                continue
            if c in '\'"':
                gequotet = True
                if c == "'":
                    ende = self.t.find(c, i + 1)
                else:
                    # Doppelt gequotet: ein maskiertes Anführungszeichen beendet nicht.
                    ende = i + 1
                    while ende < self.n and self.t[ende] != '"':
                        ende += 2 if self.t[ende] == '\\' else 1
                if ende == -1 or ende > self.n:
                    ende = self.n
                teil = self.t[i + 1:ende]
                wort.append(_DQ_MASKE.sub(r'\1', teil.replace('\\\n', '')) if c == '"' else teil)
                i = ende + 1
                continue
            if c == '\\':
                gequotet = True
                if i + 1 < self.n:
                    wort.append(self.t[i + 1])
                i += 2
                continue
            wort.append(c)
            i += 1
        if wort:
            wartend.append((''.join(wort), gequotet, tabs, tiefe, befehl, unsicher))
        return i

    def _pruefe_zeilen(self, start, ende, art='heredoc', auch_maskiert=False):
        """Merkt Backticks in den Zeilen zwischen start und ende (maskierte nur auf Wunsch)."""
        i = start
        while i < ende:
            zeilenende = self.t.find('\n', i, ende)
            if zeilenende == -1:
                zeilenende = ende
            zeile = self.t[i:zeilenende]
            k = 0
            while k < len(zeile):
                if zeile[k] == '\\' and not auch_maskiert:
                    k += 2
                    continue
                if zeile[k] == '`':
                    self._merke(art, i, zeilenende)
                    break
                k += 1
            i = zeilenende + 1

    def _heredoc_koerper(self, i, wartend):
        """i zeigt auf den Zeilenanfang nach der Kopfzeile. Verbraucht die fälligen Körper."""
        for delim, gequotet, tabs, _tiefe, befehl, unsicher in wartend:
            an_shell = befehl.liest_skript_von_stdin()
            start = i
            gefunden = False
            while i < self.n and not unsicher:
                ende = self.t.find('\n', i)
                if ende == -1:
                    ende = self.n
                vergleich = self.t[i:ende]
                if not gequotet:
                    # Im ungequoteten Heredoc verbindet Bash fortgesetzte Zeilen vor dem
                    # Vergleich mit dem Delimiter.
                    while _fortgesetzt(vergleich) and ende < self.n:
                        weiter = self.t.find('\n', ende + 1)
                        if weiter == -1:
                            weiter = self.n
                        vergleich = vergleich[:-1] + self.t[ende + 1:weiter]
                        ende = weiter
                if tabs:
                    vergleich = vergleich.lstrip('\t')
                if vergleich == delim:
                    gefunden = True
                    break
                i = ende + 1
            koerper_ende = i if gefunden else self.n
            if an_shell:
                self._pruefe_zeilen(start, koerper_ende, 'zweite-shell', auch_maskiert=True)
            elif not gequotet or not gefunden:
                # Ungequotet expandiert Bash den Körper; ohne gefundenen Abschluss ist nicht
                # belegt, dass ein gequoteter Körper wörtlich ist.
                self._pruefe_zeilen(start, koerper_ende)
            if not gefunden:
                return self.n
            i = ende + 1
        return min(i, self.n)

    def befehl(self, i, closer, verbund=False):
        """Befehlskontext (oberste Ebene oder Inneres von '$(...)'). Endet hinter ')'.

        verbund: Inneres einer Verbundzuweisung a=(...); dort beginnt '[' am Wortanfang einen
        arithmetischen Index.
        """
        tiefe = 0
        case_tiefe = 0
        wartend = []
        wortanfang = True
        wort = []   # Rohform des laufenden Worts (Quotezeichen bleiben stehen)
        wert = []   # Wert des laufenden Worts nach Quote-Entfernung (Näherung)
        # muster: innerhalb einer Fallauswahl steht ein Muster, kein Befehl (nach "in" und ";;").
        # zuweisung: ein Wort an dieser Stelle kann eine Zuweisung sein (vor dem Befehlsnamen
        # oder hinter declare und Verwandten); dort ist name[...] ein arithmetischer Index.
        zustand = {'befehl': _Befehl(), 'position': True, 'wort_position': True,
                   'muster': False, 'case_kopf': False, 'zuweisung': True, 'deklaration': False}

        def wortende():
            nonlocal case_tiefe
            w = ''.join(wort)
            if w:
                cmd = zustand['befehl']
                w_wert = ''.join(wert)
                # Auch der erste Teil eines gequoteten Worts zählt ("powershell -Command -"),
                # nicht jeder Teil: sonst macht das Wort "SSH" in einer Commit-Message diese
                # zum Befehl mit zweiter Shell.
                cmd.namen.update(_befehlsname(t) for t in [w_wert] + w_wert.split()[:1])
                # PowerShell als Empfänger auch tiefer im Wort ("ssh host powershell -Command -").
                cmd.powershell = cmd.powershell or any(
                    _befehlsname(t) in _POWERSHELL for t in w_wert.split())
                an_position = zustand['wort_position']
                # Schlüsselwort nur ungequotet und an grammatischer Befehlsposition; an
                # Musterposition zählt allein "esac".
                if zustand['muster']:
                    if w == 'esac' and case_tiefe:
                        case_tiefe -= 1
                        zustand['muster'] = False
                elif an_position and w == 'case':
                    case_tiefe += 1
                    zustand['case_kopf'] = True
                elif an_position and w == 'esac' and case_tiefe:
                    case_tiefe -= 1
                elif zustand['case_kopf'] and w == 'in':
                    zustand['case_kopf'] = False
                    zustand['muster'] = True
                zustand['position'] = an_position and w in _BEFEHLSPOSITION
                if zustand['deklaration'] or zustand['position']:
                    zustand['zuweisung'] = True
                elif zustand['zuweisung'] and not _ZUWEISUNG.match(w):
                    # Erstes Wort, das keine Zuweisung ist: der Befehlsname.
                    if cmd.name is None:
                        cmd.name = _befehlsname(w_wert)
                    zustand['zuweisung'] = zustand['deklaration'] = (
                        _befehlsname(w_wert) in _DEKLARATION)
            wort.clear()
            wert.clear()
            zustand['wort_position'] = zustand['position']

        def befehlsende():
            wortende()
            cmd = zustand['befehl']
            if cmd.zweite_shell():
                for start, ende in cmd.stellen:
                    self._merke('zweite-shell', start, ende)
            elif cmd.name in _INDEX_AUSWERTEND and (cmd.name != 'printf' or '-v' in cmd.namen):
                # printf wertet nur das Ziel von -v aus, nicht Format und Argumente.
                for start, ende in cmd.stellen:
                    if _INDEX_MIT_BACKTICK.search(_ansi_dekodiere(self.t[start:ende])):
                        self._merke('index-auswertung', start, ende)
            zustand['befehl'] = _Befehl()
            zustand['position'] = True
            zustand['wort_position'] = True
            zustand['zuweisung'] = True
            zustand['deklaration'] = False

        def stelle(start, ende):
            zustand['befehl'].stellen.append((start, ende))

        while i < self.n:
            c = self.t[i]
            nach = self._at(i + 1)
            vor = self._at(i - 1)
            if c == '\\':
                if nach != '\n':
                    if nach == '`':
                        # Ausschnitt bis zur Zeile, damit die Meldung den Abschnitt zeigt.
                        zeilenende = self.t.find('\n', i)
                        stelle(i, self.n if zeilenende == -1 else zeilenende)
                    wortanfang = False
                    wort.append('\\')
                    wert.append(nach)
                i += 2
                continue
            if c in ' \t':
                wortende()
                wortanfang = True
                i += 1
                continue
            if c == '\n':
                befehlsende()
                wortanfang = True
                i += 1
                # Ein Heredoc beginnt erst, wenn die Zeile auf seiner Klammertiefe endet, nicht
                # an einem Zeilenende innerhalb einer Prozesssubstitution oder Subshell.
                due = [e for e in wartend if tiefe <= e[3]]
                if due:
                    wartend = [e for e in wartend if tiefe > e[3]]
                    i = self._heredoc_koerper(i, due)
                continue
            if c == '#' and wortanfang:
                ende = self.t.find('\n', i)
                i = self.n if ende == -1 else ende
                continue
            if c == '(' and nach == '(' and wortanfang:
                i = self._arith(i + 2)
                wortanfang = False
                continue
            if c == '[' and ((verbund and wortanfang) or (
                    zustand['zuweisung'] and _NAME.match(''.join(wort)))):
                # Index einer Zuweisung (a[...]=, a=([...]=...)): arithmetisch, ein '<<' darin
                # ist kein Heredoc.
                ende = self._arith(i + 1, ']')
                wort.append(self.t[i:ende])
                wert.append(self.t[i:ende])
                wortanfang = False
                i = ende
                continue
            if c == '(' and zustand['zuweisung'] and _VERBUND.match(''.join(wort)):
                ende = self.befehl(i + 1, ')', verbund=True)
                wort.append(self.t[i:ende])
                wert.append(self.t[i:ende])
                wortanfang = False
                i = ende
                continue
            if c == '<' and nach == '<':
                wortende()
                if self._at(i + 2) == '<':
                    i += 3
                else:
                    i = self._heredoc_kopf(i + 2, wartend, tiefe, zustand['befehl'])
                wortanfang = True
                continue
            if c == '<' and nach == '(' or c == '>' and nach == '(':
                # Prozesssubstitution: eigene Ebene wie $(...).
                wortende()
                i = self.befehl(i + 2, ')')
                wortanfang = False
                continue
            if c in '<>' or (c == '&' and (vor in '<>' or nach == '>')):
                # Umleitung: beendet das Wort, nicht den einfachen Befehl.
                wortende()
                wortanfang = True
                i += 1
                continue
            if c in _BEFEHLSTRENNER:
                befehlsende()
                wortanfang = True
                if c == ';' and nach in ';&' and case_tiefe > 0:
                    # Zweigende ;; ;& ;;& : danach folgt ein Muster oder esac.
                    zustand['muster'] = True
                    i += 3 if self.t[i + 1:i + 3] == ';&' else 2
                    continue
                if c == '(' and zustand['muster'] and case_tiefe > 0:
                    pass  # optionale öffnende Musterklammer, auch innerhalb einer Subshell
                elif c == '(':
                    tiefe += 1
                elif c == ')':
                    if zustand['muster'] and case_tiefe > 0:
                        # Musterklammer des aktiven case-Zweigs, auch innerhalb einer Subshell;
                        # danach folgt ein Befehl.
                        zustand['muster'] = False
                    elif tiefe > 0:
                        tiefe -= 1
                    elif case_tiefe > 0:
                        pass
                    elif closer == ')':
                        return i + 1
                i += 1
                continue
            if c == "'":
                ende = self._einfach(i + 1)
                inhalt = self.t[i + 1:ende - 1]
                if '`' in inhalt:
                    stelle(i, ende)
                wortanfang = False
                wort.append("'")
                wert.append(inhalt)
                i = ende
                continue
            wortanfang = False
            if c == '$' and nach == "'":
                ende = self._ansi(i + 2)
                inhalt = _ansi_dekodiere(self.t[i + 2:ende - 1])
                if '`' in inhalt:
                    stelle(i, ende)
                wort.append('$')
                wert.append(inhalt)
                i = ende
                continue
            if c == '$' and self.t[i + 1:i + 3] == '((':
                wort.append('$')
                i = self._arith(i + 3)
                continue
            if c == '$' and nach == '[':
                wort.append('$')
                i = self._arith(i + 2, ']')
                continue
            if c == '$' and nach == '(':
                wort.append('$')
                i = self.befehl(i + 2, ')')
                continue
            if c == '$' and nach == '{':
                wort.append('$')
                ende = self._param(i + 2, 'ungequotet')
                # Standardwert mit Backtick, auch ANSI-C-kodiert, für Regel 2.
                if '`' in _ansi_dekodiere(self.t[i:ende]):
                    stelle(i, ende)
                i = ende
                continue
            if c == '"':
                ende = self.doppelt(i + 1)
                inhalt = self.t[i + 1:ende - 1]
                if '`' in inhalt:
                    stelle(i, ende)  # maskiert oder in ${...}, für Regel 2
                wort.append('"')
                wert.append(_DQ_MASKE.sub(r'\1', inhalt.replace('\\\n', '')))
                i = ende
                continue
            if c == '`':
                wort.append('`')
                wert.append('`')
                i = self._backtick(i, 'ungequotet')
                continue
            wort.append(c)
            wert.append(c)
            i += 1
        befehlsende()  # letztes Wort ohne nachfolgenden Trenner
        return self.n

    def doppelt(self, i):
        """i zeigt hinter dem öffnenden '"'. Endet hinter dem schließenden."""
        while i < self.n:
            c = self.t[i]
            nach = self._at(i + 1)
            if c == '\\':
                i += 2
                continue
            if c == '"':
                return i + 1
            if c == '$' and self.t[i + 1:i + 3] == '((':
                i = self._arith(i + 3)
                continue
            if c == '$' and nach == '[':
                i = self._arith(i + 2, ']')
                continue
            if c == '$' and nach == '(':
                i = self.befehl(i + 2, ')')
                continue
            if c == '$' and nach == '{':
                i = self._param(i + 2, 'doppelt')
                continue
            if c == '`':
                i = self._backtick(i, 'doppelt')
                continue
            i += 1
        return self.n


def entscheide(befehl):
    """Der Einstieg des Hooks: Vorfilter plus Scanner. Die Selbstprobe läuft über ihn."""
    # Ohne Backtick und ohne Backslash kann auch $'...' keinen Backtick kodieren.
    if '`' not in befehl and '\\' not in befehl:
        return []
    return finde(befehl)


def finde(befehl):
    """Liste von (art, ausschnitt) für jeden ausführbaren Backtick-Abschnitt."""
    return _Scanner(befehl).lauf()


_ORT = {
    'doppelt': 'in doppelten Anführungszeichen',
    'heredoc': 'im Heredoc mit ungequotetem oder nicht gefundenem Delimiter',
    'ungequotet': 'ungequotet',
    'zweite-shell': 'in einem Befehl, der eine zweite Shell nennt (bash, sh, ssh, eval)',
    'index-auswertung': 'im Index eines Arguments, das unset, let, test, printf -v, declare '
                        'oder ein verwandtes Builtin ein zweites Mal auswertet',
}


def meldung(treffer):
    teile = [_ORT.get(art, art) + ': ' + ausschnitt for art, ausschnitt in treffer[:5]]
    return (
        'Backtick-Sperre (ADR-2026-11-23-174719): Die Shell würde Backtick-Abschnitte als Befehl '
        'ausführen, vermutlich ist Markdown-Inline-Code gemeint. Gefunden: '
        + ' | '.join(teile)
        + '. Ausweg: (1) den Text oder das Skript mit dem Write-Werkzeug als Datei schreiben und '
          'die Datei aufrufen, oder (2) einen Heredoc mit gequotetem Delimiter am Kommandoanfang '
          "verwenden (cat <<'EOF' > datei ... EOF). Eine gewollte Befehlssubstitution als $(...) "
          'schreiben, einen gewollten wörtlichen Backtick mit Backslash maskieren oder in einfache '
          'Anführungszeichen setzen. PowerShell über ssh per stdin übergeben: '
          "ssh <host> \"powershell -NoProfile -Command -\" <<'PSEOF' ... PSEOF."
    )


def main():
    try:
        raw = sys.stdin.buffer.read().decode('utf-8', errors='replace')
    except Exception:
        return 0
    if not raw.strip():
        return 0
    try:
        daten = json.loads(raw)
    except Exception:
        return 0
    if not isinstance(daten, dict) or daten.get('tool_name') != 'Bash':
        return 0
    eingabe = daten.get('tool_input') or {}
    befehl = eingabe.get('command') if isinstance(eingabe, dict) else None
    if not isinstance(befehl, str):
        return 0
    treffer = entscheide(befehl)
    if not treffer:
        return 0
    aus = {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                  'permissionDecision': 'deny',
                                  'permissionDecisionReason': meldung(treffer)}}
    sys.stdout.write(json.dumps(aus, ensure_ascii=True))
    return 0


# --- Selbstprobe -----------------------------------------------------------------------------
# Positivfälle: (name, befehl, mindestzahl_treffer). Die ersten beiden sind die Vorfälle vom
# 21. und 23.11.2026 in der Bauart, in der sie abgesetzt wurden; die mit "codex-" beginnenden sind die
# Befunde der Codex-Zweitprüfung vom 23.11.2026, bei denen die erste Fassung den Kontext verlor.
_POSITIV = [
    ('vorfall-2026-11-21',
     "python -c \"import pathlib; p=pathlib.Path('session-state.md'); t=p.read_text(encoding='utf-8'); "
     "t=t.replace('ALT', 'Nächster Schritt nach Freigabe: `pwsh -NoProfile -File "
     "werkzeug/Invoke-PisaAltKeyBereinigung.ps1 -Apply -ConfirmProd` auf PROD'); "
     "p.write_text(t, encoding='utf-8')\"", 1),
    ('vorfall-2026-11-23',
     "python -I -c \"import pathlib; p=pathlib.Path('session-state.md'); t=p.read_text(encoding='utf-8'); "
     "t=t.replace('ALT', 'Lauf mit `-Apply -ConfirmProd` erst nach `--vor-ausfuehrung`, "
     "Entscheidungsliste `konfliktgruppen-timo.csv`'); p.write_text(t, encoding='utf-8')\"", 3),
    ('echo-inline-code', 'echo "Text mit `inline` Code" > notiz.md', 1),
    ('commit-message', 'git commit -m "Fix für `foo` eingebaut" -- datei.py', 1),
    ('heredoc-ungequotet', 'cat <<EOF > notiz.md\nText mit `inline` Code\nEOF\necho fertig', 1),
    ('verschachtelt', 'echo "$(echo "a `b` c")"', 1),
    ('ungequotete-altform', 'echo Heute ist `date +%F`', 1),
    ('offener-backtick', 'echo "Exit `$LASTEXITCODE"', 1),
    ('codex-param-standardwert', 'echo "${TITEL:-"Text mit `inline` Code"}"', 1),
    ('codex-param-hochkomma', 'echo "${TITEL:-"it\'s `inline`"}" && echo fertig', 1),
    ('codex-maskiertes-leerzeichen', 'ls datei\\ #x; echo "a `b` c"', 1),
    ('codex-kommentar-nach-subshell', "(cd /tmp)# it's ok\necho \"a `b` c\"", 1),
    ('codex-ansi-delimiter', "cat <<$'EOF' > f.md\nwörtlich `x`\nEOF\necho \"a `b` c\"", 1),
    ('codex-heredoc-ebenen', "cat <<'EOF' > f.md $(echo x\necho \"a `b` c\")\nwörtlich `x`\nEOF", 1),
    ('codex-case-in-substitution', 'x=a; echo "$(case $x in a) echo "it\'s `b`";; esac)"', 1),
    ('codex-arithmetik', 'echo $(( $(printf "%s" "`b`") + 1 ))', 1),
    ('heredoc-gequotet-ohne-abschluss', "cat <<'EOF' > f.md\nText mit `inline`\n", 1),
    # Befunde des Inspektors vom 23.11.2026 (erste Fassung) und bindende Fälle je Bedingung.
    ('arithmetik-in-doppelt', 'echo "$(( `zaehle` + 1 ))"', 1),
    ('hochkomma-bricht-einfach', "echo 'Jürgen's `cmd` und don't'", 1),
    ('innere-shell-bash-c', "bash -c 'echo \"Text mit `inline` Code\"'", 1),
    ('innere-shell-ssh', "ssh -o BatchMode=yes host 'echo \"a `b` c\"'", 1),
    ('ansi-mit-maskiertem-hochkomma', "echo $'a\\'b' \"x `y` z\"", 1),
    ('raute-mitten-im-wort', 'echo a#"`x`"', 1),
    # Codex-Zweitprüfung Lauf 2 (23.11.2026).
    ('codex2-prozesssubstitution',
     "cat <<'EOF' - <(printf x\necho \"a `b` c\") > f.md\nwörtlich `x`\nEOF", 1),
    ('codex2-heredoc-fortsetzung', "cat <<EOF > f.md\nzeile \\\nEOF\n'wörtlich `b`'\nEOF", 1),
    ('codex2-case-als-argument', 'echo "$(grep -c case f.md) it\'s `b`"', 1),
    ('codex2-ssh-mit-praefix', "LC_ALL=C ssh host 'echo \"a `b` c\"'", 1),
    ('codex2-bash-cx', "bash -cx 'echo \"a `b` c\"'", 1),
    ('codex2-gequoteter-shellname', "\"bash\" -c 'echo \"a `b` c\"'", 1),
    ('codex2-zusammengesetztes-skript', "bash -c 'echo ok; ''echo \"a `b` c\"'", 1),
    ('codex2-ansi-skript', "bash -c $'echo \"a `b` c\"'", 1),
    ('eval-einfach-gequotet', "eval 'echo \"a `b` c\"'", 1),
    ('maskiert-an-zweite-shell', 'bash -c "echo \\"a \\`b\\` c\\""', 1),
    ('heredoc-an-zweite-shell', "bash <<'EOF'\necho \"a `b` c\"\nEOF", 1),
    # Codex-Zweitprüfung Lauf 3 (23.11.2026), gelöst durch Regel 2 ohne Deutung.
    ('codex3-umleitung', "bash 2>/dev/null -c 'echo \"a `b` c\"'", 1),
    ('codex3-heredoc-vorangestellt', "<<'EOF' bash\necho \"a `b` c\"\nEOF", 1),
    ('codex3-heredoc-nach-umleitung', "> aus.txt bash <<'EOF'\necho \"a `b` c\"\nEOF", 1),
    ('codex3-ungequoteter-heredoc-an-bash', 'bash <<EOF\necho "a \\`b\\` c"\nEOF', 1),
    ('codex3-ansi-zeilenumbruch', "bash -c $'# kommentar\\necho \"a `b` c\"'", 1),
    ('codex3-ungequotet-maskiert', 'bash -c echo\\ \\"a\\ \\`b\\`\\ c\\"', 1),
    ('codex3-case-nach-datenwort-if', 'echo "$(echo if case) it\'s `b`"', 1),
    ('codex3-eval-mehrteilig', "eval 'echo \"a' '`b` c\"'", 1),
    ('codex3-ssh-mehrteilig', "ssh -o BatchMode=yes host 'echo \"a' '`b` c\"'", 1),
    ('codex3-ansi-delimiter-dekodiert',
     "cat <<$'E\\x4fF' > f.md\nwörtlich\nEOF\necho \"a `b` c\"\nE\\x4fF", 1),
    ('ssh-skript-mit-maskiertem-backtick',
     "ssh -o BatchMode=yes host 'grep -o \"Fassung \\`[^\\`]*\\`\" probe.md; echo fertig'", 1),
    # Codex-Zweitprüfung Lauf 4 (23.11.2026).
    ('codex4-ansi-kodierter-backtick', "bash -c $'echo \\x60b\\x60'", 1),
    ('codex4-param-standardwert-regel2', "eval ${SKRIPT:-'`b`'}", 1),
    ('codex4-doppelt-gequoteter-delimiter',
     'cat <<"E\\$F" > f.md\nwörtlich\nE$F\necho "a `b` c"\nE\\$F', 1),
    ('codex4-case-muster-case',
     'x=a; echo "$(case $x in b) echo eins;; case) echo zwei;; esac) it\'s `c`"', 1),
    ('codex4-fortsetzung-im-shellnamen', '"ba\\\nsh" -c \'echo "a `b` c"\'', 1),
    # Codex-Zweitprüfung Lauf 5 (23.11.2026).
    ('codex5-kodierter-standardwert', "eval ${S:-$'\\x60b\\x60'}", 1),
    ('codex5-cr-im-heredoc', 'cat <<EOF > f.md\nEOF\r\nText `b` hier\nEOF', 1),
    # Codex-Zweitprüfung Lauf 6 (23.11.2026).
    ('codex6-ansi-standardwert-hochkomma', "echo ${X:-$'it\\'s'}; echo \"a `b` c\"", 1),
    ('codex6-delimiter-maskiertes-anfuehrungszeichen', 'bash <<"E\\"F"\necho "a `b` c"\nE"F', 1),
    # Inspektor am Endstand nach Runde 6 (23.11.2026): Hochkomma in Arithmetik und Index ist ein
    # Zeichen (Gruppe A); $[...], Zuweisungs-Index und Delimiter mit Expansion (Gruppe B).
    # Fälle mit arithmetischem Fehler laufen in einer Subshell, damit das Skript weiterläuft.
    ('r7-arith-param-hochkomma', "X=; ( echo $(( ${X:-'`b`'} + 0 )) ); true", 1),
    ('r7-arith-param-in-doppelt', "X=; ( echo \"$(( ${X:-'`b`'} + 0 ))\" ); true", 1),
    ('r7-arith-befehl-param', "X=; (( ${X:-'`b`'} + 0 )); true", 1),
    ('r7-param-arith-param', "X=; Y=; ( echo ${X:-$(( ${Y:-'`b`'} + 0 ))} ); true", 1),
    ('r7-index-in-param', "a=(1 2); X=; ( echo ${a[${X:-'`b`'}0]} ); true", 1),
    ('r7-for-arith-param', "X=; ( for (( i=${X:-'`b`'}0; i<1; i++ )); do :; done ); true", 1),
    ('r7-arith-ansi', "X=; ( echo $(( ${X:-$'`b`'} + 0 )) ); true", 1),
    ('r7-alt-arith-param', "X=; ( echo $[ ${X:-'`b`'} + 0 ] ); true", 1),
    ('r7-alt-arith-heredoc', 'echo $[ 1 <<"2" ]\necho "`b`"\n2', 1),
    ('r7-index-zuweisung-heredoc', 'a[1<<"2"]=5\necho "`b`"\n2]=5', 1),
    ('r7-verbundzuweisung', "X=; a=([${X:-'`b`'}0]=1); true", 1),
    ('r7-index-nach-zuweisung', "X=; ( Y=1 a[${X:-'`b`'}0]=5 ); true", 1),
    ('r7-zuweisung-plus', "X=; ( a[${X:-'`b`'}0]+=5 ); true", 1),
    ('r7-declare-index', "X=; declare a[${X:-'`b`'}0]=5; true", 1),
    ('r7-delimiter-befehlssubstitution',
     "cat <<$(x) >/dev/null\n$\ncat <<'Z' >/dev/null\n$(x)\necho \"`b`\"\nZ", 1),
    ('r7-delimiter-param-leerzeichen',
     "X=; cat <<${X:-a b} >/dev/null\n${X:-a\ncat <<'Z' >/dev/null\n${X:-a b}\necho \"`b`\"\nZ", 1),
    # Nachprüfung Runde 7 (23.11.2026): Bash paart Hochkommas beim Suchen des Schlusses von
    # Arithmetik und Index (B1); Offset und Länge eines Ausschnitts sind arithmetisch (B2);
    # Builtins werten einen einfach gequoteten Index ein zweites Mal aus (H1).
    ('r8-alt-arith-hochkomma-schluss', "( echo $[ 0 ']'`b`'' ] ); true", 1),
    ('r8-index-zuweisung-hochkomma', "( a[']'`b`'']=1 ); true", 1),
    ('r8-index-param-hochkomma', "a=(1); ( echo ${a[']'`b`'']} ); true", 1),
    ('r8-verbund-hochkomma', "( a=([']'`b`'']=1) ); true", 1),
    ('r8-declare-hochkomma', "( declare a[']'`b`'']=1 ); true", 1),
    ('r8-arith-hochkomma-schluss', "X=; ( echo $(( 0 '))'`b`'' )) ); true", 1),
    ('r8-arith-befehl-hochkomma-schluss', "( (( 0 '))'`b`'' )) ); true", 1),
    ('r8-ausschnitt-offset', "X=abc; ( echo ${X:'`b`'} ); true", 1),
    ('r8-ausschnitt-laenge', "X=abc; ( echo ${X:0:'`b`'} ); true", 1),
    ('r8-ausschnitt-array', "a=(1 2); ( echo ${a[@]:'`b`'} ); true", 1),
    ('r8-ausschnitt-ansi', "X=abc; ( echo ${X:$'`b`'} ); true", 1),
    ('r8-ausschnitt-param', "X=abc; ( echo ${X:${Y:-'`b`'}:1} ); true", 1),
    ('r8-ausschnitt-positional', "set -- a b; ( echo ${@:${Y:-'`b`'}} ); true", 1),
    ('r8-unset-index', "a=(1); unset 'a[`b`]'; true", 1),
    ('r8-let-index', "( let 'a[`b`]=1' ); true", 1),
    ('r8-test-v-index', "( test -v 'a[`b`]' ); true", 1),
    ('r8-doppelklammer-v-index', "( [[ -v 'a[`b`]' ]] ); true", 1),
    ('r8-printf-v-index', "( printf -v 'a[`b`]' x ); true", 1),
    ('r8-declare-index-einfach', "( declare 'a[`b`]=1' ); true", 1),
    # Nachprüfung Runde 8: zwischen zwei Hochkommas startet $( keinen eigenen Leser.
    ('r9-arith-hochkomma-befehl', '( echo $(( \'$(\' )) ); echo "\'\'`b`\'"', 1),
    ('r9-index-hochkomma-befehl', '( a[\'$(\']=1 ); echo "\'\'`b`\'"', 1),
    ('r9-ausschnitt-hochkomma-befehl', 'X=abc; ( echo ${X:\'$(\'} ); echo "\'\'`b`\'"', 1),
    ('r9-wait-p-index', "( sleep 0 & wait -n -p 'v[`b`]' ); true", 1),
]

# Grauzonenfälle: ähneln dem Muster und dürfen NICHT treffen.
_GRAUZONE = [
    ('dollar-klammer', 'echo "Stand $(date +%F)" && echo "$(git rev-parse HEAD)"'),
    ('heredoc-einfach-gequotet', "cat <<'EOF' > notiz.md\nText mit `inline` und $(nicht) Code\nEOF"),
    ('heredoc-doppelt-gequotet', 'cat <<"EOF" > notiz.md\nText mit `inline` Code\nEOF'),
    ('heredoc-maskiert', 'cat <<\\EOF > notiz.md\nText mit `inline` Code\nEOF'),
    ('heredoc-ansi-gequotet', "cat <<$'EOF' > notiz.md\nText mit `inline` Code\nEOF\necho fertig"),
    ('heredoc-tabs-gequotet', "cat <<-'EOF' > notiz.md\n\tText mit `inline` Code\n\tEOF"),
    ('einfach-gequotet', "echo 'Text mit `inline` Code' > notiz.md"),
    ('einfach-gequotet-vor-doppelt-gequotet', "grep -n 'a`b`c' datei.md && echo \"ok: $(wc -l < datei.md)\""),
    ('maskierter-backtick', 'echo "wörtlich \\`x\\` bleibt Text"'),
    ('einfach-gequotet-in-dollar-klammer', "echo \"$(printf '%s' 'a `b` c')\""),
    ('python-einfach-gequotet', "python -c 'print(\"Text mit `inline`\")'"),
    ('kommentar', 'ls -la # "Kommentar mit `x`"'),
    ('kommentar-mit-hochkomma', "echo ok # it's fine\necho 'x `y`'"),
    ('arithmetik-und-heredoc', "echo $(( 1 << 2 )) && cat <<'EOF' > f.md\n`x`\nEOF"),
    ('arithmetik-befehl', "(( x = 1 << 2 )) && echo 'Text mit `inline`'"),
    ('here-string', "cat <<< 'Text mit `inline`'"),
    ('ansi-c', "echo $'Text mit `inline` und \\' Hochkomma'"),
    ('case-ohne-backtick', 'r=$(case $x in a) echo "eins";; b) echo "zwei";; esac); echo "$r"'),
    ('param-ohne-backtick', 'echo "${TITEL:-"Standard"}" "${X#*/}"'),
    ('heredoc-ungequotet-maskiert', 'cat <<EOF > f.md\nwörtlich \\`x\\` bleibt Text\nEOF'),
    ('subshell-in-substitution', "echo \"$( (echo a); echo 'x `y` z' )\""),
    ('maskiertes-hochkomma', "echo \\' 'x `y` z'"),
    ('innere-shell-ohne-backtick', "bash -c 'echo \"$(date +%F)\"' && echo 'x `y` z'"),
    ('kein-shell-schalter', "printf '%s' 'x `y` z' && grep -c 'a`b' f.md"),
    ('commit-mit-heredoc', "git commit -m \"$(cat <<'EOF'\nTitel mit `inline` Code\n\nText `x`.\nEOF\n)\" -- datei.md"),
    ('python-heredoc-gequotet', "python - <<'EOF'\nprint(\"Text mit `inline`\")\nEOF"),
    ('case-wort-ohne-backtick', 'echo "$(grep -c case f.md) it\'s fine" && echo \'x `y` z\''),
    ('ssh-heredoc-powershell', "ssh host \"powershell -NoProfile -Command -\" <<'PSEOF'\nWrite-Host \"a`tb\"\nPSEOF"),
    ('python-heredoc-nennt-ssh', "python - <<'EOF'\n# per ssh host und bash -c\nprint(\"Text mit `inline`\")\nEOF"),
    ('commit-heredoc-nennt-bash', "git commit -m \"$(cat <<'EOF'\nbash -c erklärt `x`\nEOF\n)\" -- f.md"),
    ('umleitung-ohne-shell', "printf '%s' 'x `y` z' > f.md 2>&1"),
    ('ssh-doppelsprung-powershell-heredoc',
     "ssh host \"ssh host2 powershell -NoProfile -Command -\" <<'PSEOF'\nWrite-Host \"a`tb\"\nPSEOF"),
    ('codex6-case-optionale-klammer', "echo \"$( (case a in (a) echo 1;; esac); echo 'x `y` z' )\""),
    ('codex5-case-in-subshell', "echo \"$( (case a in a) echo 1;; esac); echo 'x `y` z' )\""),
    ('commit-message-nennt-ssh-maskiert', 'git commit -m "Läuft ohne SSH, Option \\`--limit\\` neu" -- f.py'),
    ('heredoc-fortsetzung-maskiert', "cat <<EOF > f.md\nzeile \\\\\nEOF\necho 'x `y` z'"),
    # Gegenstücke zu Runde 7: einfach gequotet im ungequoteten ${...} bleibt wörtlich, ein
    # Index ohne Zuweisungsstelle ist Text, dort beginnt '<<' einen echten Heredoc.
    ('r7-param-standardwert-einfach', "X=; echo ${X:-'`b`'}"),
    ('r7-let-param', "X=; let x=${X:-'`b`'}0; true"),
    ('r7-index-ohne-zuweisung', "X=; echo a[${X:-'`b`'}0]=5"),
    ('r7-echo-index-heredoc', 'echo a[1<<"2"]=5\necho "`b`"\n2]=5'),
    ('r7-arith-schiebe-zuweisung', "x=1; (( x <<= 1 )); echo \"$x\" && echo 'x `y` z'"),
    # Gegenstücke zu Runde 8: gewöhnliche Ausschnitte, ein Alternativwert bleibt wörtlich,
    # printf ohne -v wertet keinen Index aus.
    ('r8-ausschnitt-negativ', "X=abc; echo ${X: -1} && echo 'q `r` s'"),
    ('r8-ausschnitt-doppelt', "X=abc; echo \"${X:1:2}\" && echo 'q `r` s'"),
    ('r8-ausschnitt-array-doppelt', "a=(1 2); echo \"${a[@]:1}\" && echo 'q `r` s'"),
    ('r8-alternativwert-einfach', "X=1; echo ${X:+'`b`'}"),
    ('r8-printf-markdown-link', "printf '%s\\n' '- [`b`](link)'"),
    ('ohne-backtick', 'git status --short && echo "fertig"'),
]


# Pflichtfälle aus Kriterium 1 des ADR, unabhängig von den Listen festgehalten: fehlt einer
# oder steht er doppelt, scheitert die Selbstprobe.
# Der SHA-256-Präfix des Befehlstexts bindet den Inhalt, nicht nur den Namen.
_PFLICHT_POSITIV = {'vorfall-2026-11-21': 1, 'vorfall-2026-11-23': 3}
_PFLICHT_GRAUZONE = {'dollar-klammer', 'heredoc-einfach-gequotet', 'einfach-gequotet',
                     'einfach-gequotet-vor-doppelt-gequotet', 'maskierter-backtick',
                     'einfach-gequotet-in-dollar-klammer'}
_PFLICHT_HASH = {
    'vorfall-2026-11-21': '252bda995b559aaa',
    'vorfall-2026-11-23': 'c4edba7955ab5c69',
    'dollar-klammer': '6be371f9334a05f3',
    'einfach-gequotet': 'bcd26e6218a76a7a',
    'einfach-gequotet-in-dollar-klammer': 'e8e916b636106d45',
    'einfach-gequotet-vor-doppelt-gequotet': 'c85515f9b35cc002',
    'heredoc-einfach-gequotet': '4bcb007f9cdb5a08',
    'maskierter-backtick': 'e8811c6b06288913',
}


def selbstprobe():
    erkenner = entscheide
    if os.environ.get('BASH_BACKTICKS_SELBSTPROBE_LEER') == '1':
        def erkenner(_befehl):
            return []
    befunde = []
    namen_p = [name for name, _b, _m in _POSITIV]
    namen_g = [name for name, _b in _GRAUZONE]
    for pflicht, mindest in _PFLICHT_POSITIV.items():
        if namen_p.count(pflicht) != 1 or dict((n, m) for n, _b, m in _POSITIV)[pflicht] < mindest:
            befunde.append('pflichtfall ' + pflicht)
    for pflicht in _PFLICHT_GRAUZONE:
        if namen_g.count(pflicht) != 1:
            befunde.append('pflichtfall ' + pflicht)
    if len(set(namen_p + namen_g)) != len(namen_p + namen_g):
        befunde.append('doppelter fallname')
    import hashlib
    texte = {n: b for n, b, _m in _POSITIV}
    texte.update({n: b for n, b in _GRAUZONE})
    for pflicht, soll in _PFLICHT_HASH.items():
        ist = hashlib.sha256(texte.get(pflicht, '').encode('utf-8')).hexdigest()[:16]
        if ist != soll:
            befunde.append('pflichtfall verändert ' + pflicht)
    positiv_treffer = 0
    for name, befehl, mindest in _POSITIV:
        treffer = erkenner(befehl)
        positiv_treffer += len(treffer)
        status = 'ok' if len(treffer) >= mindest else 'VERFEHLT'
        if status != 'ok':
            befunde.append(name)
        print(f'positiv  {status:8} {name}: {len(treffer)} Treffer (mindestens {mindest})')
        for art, ausschnitt in treffer:
            print(f'           {art}: {ausschnitt}')
    for name, befehl in _GRAUZONE:
        treffer = erkenner(befehl)
        status = 'ok' if not treffer else 'FEHLALARM'
        if treffer:
            befunde.append(name)
        print(f'grauzone {status:8} {name}: {len(treffer)} Treffer')
        for art, ausschnitt in treffer:
            print(f'           {art}: {ausschnitt}')
    if positiv_treffer == 0:
        print('VERSAGEN: null Treffer über alle Positivfälle, die Erkennung ist wirkungslos.')
        return 2
    if befunde:
        print('VERSAGEN: ' + ', '.join(befunde))
        return 1
    print(f'bestanden: {len(_POSITIV)} Positivfälle, {len(_GRAUZONE)} Grauzonenfälle')
    return 0


if __name__ == '__main__':
    if '--selbstprobe' in sys.argv[1:]:
        sys.exit(selbstprobe())
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)

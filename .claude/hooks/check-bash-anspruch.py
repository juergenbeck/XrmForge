#!/usr/bin/env python3
"""PreToolUse (Bash): liest Schreibziele aus dem Befehlstext und beansprucht sie schwach.

**Das Problem.** Ein Anspruch entsteht nur aus `Write` und `Edit`. Wer über die Shell, ein Skript
oder einen Generator schreibt, taucht im Register nicht auf: Die Datei wird für andere Sitzungen
nicht sichtbar beansprucht, und der Commit-Riegel schweigt - was aussieht wie „alles frei".

**Warum aus dem Befehlstext und nicht aus der Wirkung.** Der Versuch vom 31.08.2026 fragte, welche
Dateien sich im Zeitfenster eines Aufrufs geändert haben. In einem Baum mit zwanzig gleichzeitigen
Sitzungen kann ein Zeitfenster nicht unterscheiden, wessen Schreibvorgang es sieht; nach 33 Minuten
hatten sechs Sitzungen Fremdzuschreibungen gemeldet und der Hook wurde stillgelegt
(ADR-2026-08-31-141421). Hier wird nichts zugeordnet: Was **dieser** Befehl als Ziel nennt, ist der
eigene Satz dieser Sitzung. Was ein aufgerufenes Skript intern schreibt, bleibt unsichtbar - lieber
eine benannte Lücke als ein Falschanspruch (ADR-2026-09-01-204433).

**Der Anspruch ist schwach.** Er steht im Feld `schwache_ansprueche`, nicht in `ansprueche`. Der
warnende Melder und der Leseweg sehen ihn, der **blockende Riegel nicht** - so verlangt es der
Kanon für jede neue Anspruchsquelle, und der Grund ist der Auflösungsweg: Eine Freigabe wirkt nur
im eigenen Eintrag, wer an einem falschen Anspruch hängt, braucht eine fremde Sitzung, die
antwortet, oder `--no-verify`.

**Gelesen wird wie in der Shell (ADR-2026-12-26-105840 im Repo claudecode).** Ein `>` in
Anführungszeichen oder in einem Kommentar ist keine Umleitung, `sed -i` endet mit seinem
Teilbefehl, und ein relatives Ziel gilt ab dem Arbeitsordner der Sitzung und nach jedem `cd`. Ist
ein Ordner oder Ziel nicht bestimmbar (Variable, Befehlsersetzung), wird es ausgelassen.

Fail-open: jeder Fehler -> Exit 0, und niemals `permissionDecision`.
"""
import json
import os
import posixpath
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

_HEREDOC = re.compile(r'<<-?\s*[\'"]?([A-Za-z_][A-Za-z0-9_]*)[\'"]?')
_NICHTZIEL = ('/dev/null', '/dev/stderr', '/dev/stdout', '&1', '&2')
_PFAD = re.compile(r'^[A-Za-z0-9_./~$-][A-Za-z0-9_./~+-]*$')


def ohne_heredoc(befehl):
    """Entfernt jeden Heredoc-Körper: sein Inhalt sind Nutzdaten, keine Befehle.

    Ohne diesen Schritt liest der Erkenner Markdown-Zitatzeichen als Umleitung. Am eigenen
    Bestand von 15.723 echten Bash-Aufrufen gemessen (02.09.2026, `messung/miss_praezision.py`):
    1.007 statt 912 Nennungen. Die frühere Angabe „1.658 statt 830" stammte aus dem Prototyp
    `messung/schreibziel_erkenner.py`, also aus einer Kopie dieser Erkennung, und aus einem
    kleineren Bestand; gemessen wird seit dem 02.09.2026 dieser Hook selbst.
    """
    raus, marke = [], None
    for zeile in befehl.splitlines():
        if marke is not None:
            if zeile.strip() == marke:
                marke = None
            continue
        raus.append(zeile)
        treffer = _HEREDOC.search(zeile)
        if treffer:
            marke = treffer.group(1)
    return '\n'.join(raus)


def ist_pfad(ziel):
    """Ein Ziel muss wie ein Pfad aussehen und einen Punkt oder Schrägstrich tragen.

    Die zweite Bedingung steht als `hat_pfadtrenner_oder_punkt` getrennt und entfernt am
    Bestand von 15.744 Aufrufen 60 verschiedene „Ziele" mit 127 Nennungen (gemessen am
    02.09.2026 an diesem Hook); alle 60 wurden gelesen, es sind ausnahmslos Zahlen und
    deutsche Wörter (`0`, `Exit`, `muss`), kein einziger echter Pfad. Sie kostet also nichts
    (ADR-2026-09-01-204433). Die früheren Angaben 44/75 und 61/159 waren beide zu hoch: die
    erste stammte aus einer Prototyp-Kopie der Erkennung, die zweite aus einer Messung, deren
    Neutralisierung zu weit griff und `/dev/null` mitzählte (Abnahmebefunde 02.09.2026).
    """
    if not ziel or ziel in _NICHTZIEL or ziel.startswith('$'):
        return False
    if not _PFAD.match(ziel):
        return False
    if not hat_pfadtrenner_oder_punkt(ziel):
        return False
    return any(z.isalnum() for z in ziel)


def hat_pfadtrenner_oder_punkt(ziel):
    """Die Verschärfung als eigene benannte Bedingung, damit die Messung sie aussetzen kann.

    Sie steht getrennt, weil `messung/miss_praezision.py` ihre Kosten misst und dafür genau diese
    eine Regel neutralisieren muss. Bis zum 02.09.2026 tat die Messung das über ein angehängtes
    `.x` und hob damit still auch `_NICHTZIEL` und die Leerprüfung mit auf: `/dev/null` allein
    stand danach mit 419 Nennungen in der weiten Menge, und die daraus veröffentlichten Zahlen
    waren zu hoch (Abnahmebefund vom 02.09.2026, Runde 2).
    """
    return '/' in ziel or '.' in ziel


_VORWORTE = ('if', 'then', 'else', 'elif', 'do', 'while', 'until', 'time', '!', '{', 'sudo', 'command', 'builtin',
             'env', 'nohup')
_ZUWEISUNG = re.compile(r'^[A-Za-z_]\w*=')
_LAUFWERK = re.compile(r'^[A-Za-z]:/')
# In Anführungszeichen sind Leerzeichen und Umlaute Teil des Namens; Platzhalter und Markup nicht.
_ZITIERTER_PFAD = re.compile(r'^[^*?\[\]{}|<>"\r\n\t]+$')
_OFFEN = object()


class _Wort:
    """Ein Wort der Befehlszeile. `offen` heißt: Sein Wert steht nicht im Text (Variable, $(...))."""

    def __init__(self):
        self.text = ''
        self.offen = False
        self.zitiert = False


class _Leser:
    """Zerlegt den Befehlstext in Teilbefehle und verfolgt dabei den Ordner.

    `ordner` ist der Pfad, ab dem ein relatives Ziel gilt, oder None, wenn er unbekannt ist.
    """

    def __init__(self, ordner):
        self.ordner = ordner
        self.ziele = []
        self.pipeline = False     # Der laufende Befehl liest aus einer Pipeline.
        self.anfang = ordner      # Ordner am Beginn der laufenden &&-Kette
        self.nach_oder = _OFFEN   # Ordner nach dem Fehlerzweig von `cd x || ...`
        self.neuer_befehl()

    def neuer_befehl(self):
        self.worte = []
        self.wort = None
        self.umleitung = None   # 'ziel' nach >, 'quelle' nach <

    def zeichen(self, z, zitiert=False):
        if self.wort is None:
            self.wort = _Wort()
        self.wort.text += z
        self.wort.zitiert = self.wort.zitiert or zitiert

    def wortende(self):
        wort, self.wort = self.wort, None
        if wort is None:
            return
        if self.umleitung == 'ziel':
            self.nimm(wort)
        elif self.umleitung is None:
            self.worte.append(wort)
        self.umleitung = None

    def nimm(self, wort):
        """Merkt ein Schreibziel vor, aufgelöst gegen den aktuellen Ordner."""
        text = wort.text.replace('\\', '/')
        if wort.offen or not (ist_pfad(_LAUFWERK.sub('/', text)) or wort.zitiert and _ZITIERTER_PFAD.match(text)
                              and text not in _NICHTZIEL and hat_pfadtrenner_oder_punkt(text)
                              and any(z.isalnum() for z in text)):
            return
        pfad = self.pfad_von(wort)
        if pfad and pfad not in self.ziele:
            self.ziele.append(pfad)

    def pfad_von(self, wort):
        pfad = wort.text.replace('\\', '/')
        if pfad.startswith('~') and not wort.zitiert:
            pfad = os.path.expanduser(pfad).replace('\\', '/')
        if not (pfad.startswith('/') or _LAUFWERK.match(pfad)):
            if self.ordner is None:
                return None
            pfad = posixpath.join(self.ordner, pfad)
        return posixpath.normpath(pfad)

    def befehlsende(self, trenner=';'):
        """Schließt den Teilbefehl ab. `trenner` ist das Zeichen, das ihn beendet."""
        self.wortende()
        if trenner == '\n' and not self.worte:
            return                # Zeilenumbruch nach && oder |: Der Befehl geht weiter.
        vorher = self.ordner
        worte = self.worte
        while worte and not worte[0].zitiert and (
                worte[0].text in _VORWORTE or _ZUWEISUNG.match(worte[0].text)
                or worte is not self.worte and worte[0].text.startswith('-')):    # env -i
            worte = worte[1:]
        wechsel = bool(worte) and worte[0].text in ('cd', 'pushd', 'popd')
        if wechsel:
            self.wechsle([w for w in worte[1:] if w.text not in ('--', '-P', '-L')], worte[0].text)
        name = worte[0].text.rsplit('/', 1)[-1] if worte else ''
        if name in ('sed', 'tee'):
            for ziel in (self.sed_dateien(worte[1:]) if name == 'sed' else
                         [w for w in worte[1:] if not w.text.startswith('-')]):
                self.nimm(ziel)
        # In einer Pipeline wechselt nur der Teilprozess den Ordner.
        if self.pipeline or trenner == '|':
            self.ordner = vorher
        self.pipeline = trenner == '|'
        if trenner == '||' and wechsel and self.nach_oder is _OFFEN:
            # Rechts von || läuft nur, was nach gescheitertem cd kommt, also im alten Ordner.
            self.nach_oder, self.ordner = self.ordner, vorher
        elif self.nach_oder is not _OFFEN and trenner != '|':
            if trenner == '&&':
                self.ordner = None        # Beide Zweige laufen hier zusammen.
            elif trenner != '||':
                # Nur wenn der Fehlerzweig abbricht, steht fest, dass der Wechsel gelang.
                self.ordner = self.nach_oder if name in ('exit', 'return', 'break', 'continue') else None
                self.nach_oder = _OFFEN
        if trenner == '&':
            self.ordner, self.nach_oder = self.anfang, _OFFEN    # Die ganze Kette lief im Hintergrund.
        if trenner in (';', '\n', '&'):
            self.anfang = self.ordner
        self.neuer_befehl()

    def wechsle(self, argumente, befehl):
        if befehl == 'popd' or (argumente and (argumente[0].offen or argumente[0].text == '-')):
            self.ordner = None
        elif not argumente:
            self.ordner = os.path.expanduser('~').replace('\\', '/') if befehl == 'cd' else None
        else:
            self.ordner = self.pfad_von(argumente[0])

    @staticmethod
    def sed_dateien(rest):
        """Die Dateien eines `sed -i`: alles nach dem Skript, das selbst kein Ziel ist."""
        if not any(re.match(r'-[A-Za-z]*i|--in-place', w.text) for w in rest):
            return []
        dateien, skript_da, auslassen = [], False, False
        for w in rest:
            if auslassen:
                auslassen = False
            elif w.text in ('-e', '-f', '--expression', '--file'):
                skript_da = auslassen = True
            elif re.match(r'--expression=|--file=|-[ef].', w.text):
                skript_da = True
            elif w.text.startswith('-') or not w.text:
                continue
            elif not skript_da:
                skript_da = True
            else:
                dateien.append(w)
        return dateien

    def lies(self, text):
        i, n = 0, len(text)
        stapel = []             # offene Klammern: Zustand davor
        while i < n:
            z = text[i]
            if z == '\\':
                if i + 1 < n and text[i + 1] != '\n':
                    self.zeichen(text[i + 1], True)
                i += 2
                continue
            if z == "'":
                ende = text.find("'", i + 1)
                ende = n if ende < 0 else ende
                self.zeichen(text[i + 1:ende], True)
                i = ende + 1
                continue
            if z == '"':
                i = self.doppelt_zitiert(text, i + 1)
                continue
            if z == '`':
                ende = text.find('`', i + 1)
                self.zeichen('')
                self.wort.offen = True
                i = n if ende < 0 else ende + 1
                continue
            if z == '$':
                self.zeichen('')
                self.wort.offen = True
                if text[i + 1:i + 2] == '(':
                    stapel.append((self.ordner, self.worte, self.wort, self.umleitung, self.pipeline,
                                   self.nach_oder, self.anfang))
                    self.pipeline, self.nach_oder, self.anfang = False, _OFFEN, self.ordner
                    self.neuer_befehl()
                    i += 2
                    continue
                if text[i + 1:i + 2] == '{':
                    ende = text.find('}', i)
                    i = n if ende < 0 else ende + 1
                    continue
                i += 1
                continue
            if z == '(':
                self.wortende()
                stapel.append((self.ordner, self.worte, None, None, self.pipeline, self.nach_oder, self.anfang))
                self.pipeline, self.nach_oder, self.anfang = False, _OFFEN, self.ordner
                self.neuer_befehl()
            elif z == ')':
                self.befehlsende()
                if stapel:
                    # Ein cd in der Klammer gilt nur dort.
                    (self.ordner, self.worte, self.wort, self.umleitung, self.pipeline,
                     self.nach_oder, self.anfang) = stapel.pop()
            elif z == '#' and self.wort is None:
                ende = text.find('\n', i)
                i = n if ende < 0 else ende
                continue
            elif z in ' \t\r':
                self.wortende()
            elif z == '&' and text[i + 1:i + 2] == '>':
                self.wortende()
            elif z in ';|&\n':
                if z in '|&' and text[i + 1:i + 2] == z:
                    i += 1
                    self.befehlsende(z + z)
                else:
                    if text[i:i + 2] == '|&':
                        i += 1
                    self.befehlsende(z)
            elif z == '<':
                self.wortende()
                while text[i + 1:i + 2] in ('<', '-'):
                    i += 1
                self.umleitung = 'quelle'
            elif z == '>':
                nummer = self.wort is not None and not self.wort.zitiert and self.wort.text.isdigit()
                if nummer:
                    self.wort = None
                self.wortende()
                while text[i + 1:i + 2] in ('>', '|'):
                    i += 1
                if text[i + 1:i + 2] == '&':
                    i += 1
                    nummer = True
                # Eine nummerierte Umleitung (2>, 2>&1) ist wie bisher kein Schreibziel.
                self.umleitung = 'quelle' if nummer else 'ziel'
            else:
                self.zeichen(z)
            i += 1
        self.befehlsende()
        return self.ziele

    def doppelt_zitiert(self, text, i):
        """Liest bis zum schließenden Anführungszeichen und liefert die Stelle dahinter."""
        self.zeichen('', True)
        tiefe = 0
        while i < len(text):
            z = text[i]
            if z == '\\' and i + 1 < len(text):
                if text[i + 1] in '"\\$`':
                    self.zeichen(text[i + 1], True)
                elif text[i + 1] != '\n':
                    self.zeichen(text[i:i + 2], True)
                i += 2
                continue
            if z == '$' and text[i + 1:i + 2] == '(':
                self.wort.offen = True
                tiefe += 1
                i += 2
                continue
            if tiefe:
                tiefe += (z == '(') - (z == ')')
                i += 1
                continue
            if z == '"':
                return i + 1
            if z in '$`':
                self.wort.offen = True
            self.zeichen(z, True)
            i += 1
        return i


def schreibziele(befehl, ordner=''):
    """Schreibziele des Befehls, relativ zu `ordner` aufgelöst (leer: relativ wie geschrieben)."""
    return _Leser(ordner).lies(ohne_heredoc(befehl or ''))


def windows_pfad(pfad):
    """Git Bash schreibt `/c/Users`, das Register `C:/Users`."""
    if os.name == 'nt':
        return re.sub(r'^/([A-Za-z])(?=/|$)', lambda t: t.group(1).upper() + ':', pfad)
    return pfad


def main():
    try:
        roh = sys.stdin.read()
    except Exception:
        return 0
    if not roh:
        return 0
    try:
        daten = json.loads(roh)
    except Exception:
        return 0

    befehl = (daten.get('tool_input') or {}).get('command')
    if not befehl:
        return 0
    repo = os.environ.get('CLAUDE_PROJECT_DIR') or os.getcwd()
    ordner = os.path.realpath(daten.get('cwd') or repo).replace('\\', '/')
    ziele = [windows_pfad(z) for z in schreibziele(befehl, ordner)]
    if not ziele:
        return 0

    import sitzungsregister_lib as reg

    fremd = []
    for ziel in ziele:
        # schwach=True: dieser Hook WARNT nur, er darf deshalb auch die schwachen
        # Ansprueche anderer Sitzungen sehen. Der blockende Riegel ruft ohne den
        # Schalter auf und sieht sie weiterhin nicht (ADR-2026-09-01-204433).
        for eintrag, anspruch in reg.fremde_ansprueche(ziel, schwach=True):
            fremd.append((ziel, eintrag, anspruch))
    reg.trage_schwache_ansprueche(ziele)

    if not fremd:
        return 0

    zeilen = ['FREMDER ANSPRUCH auf ein Ziel dieses Befehls (Hook check-bash-anspruch)', '']
    for ziel, eintrag, anspruch in fremd:
        zeilen.append('  %s' % ziel)
        zeilen.append('    beansprucht von: %s' % eintrag.get('adresse'))
        zeilen.append('    Zustand: %s, Lebenszeichen %s' % (
            eintrag.get('zustand'), reg.alter_text(eintrag.get('alter_sekunden'))))
        if eintrag.get('anschreibname'):
            zeilen.append('    Erreichbar per SendMessage({to: "%s"})'
                          % (reg.anschreib_adresse(eintrag) or eintrag.get('anschreibname')))
            hinweis = reg.unterscheidungs_hinweis(eintrag)
            if hinweis:
                zeilen.append('    %s' % hinweis)
        else:
            zeilen.append('    Kein Anschreibname gemeldet: in ListAgents suchen.')
    zeilen += [
        '',
        'Gelesen wurde der Befehlstext, nicht die Wirkung: diese Ziele nennt der Aufruf selbst.',
        'Was ein aufgerufenes Skript intern schreibt, sieht dieser Hook NICHT - dort gilt weiter,',
        'dass man sich bei einer geteilten Datei selbst meldet.',
        '',
        'Nur eine Warnung. Der eigene Anspruch daraus ist SCHWACH: der Commit-Riegel blockt auf ihm',
        'nicht (ADR-2026-09-01-204433).',
    ]
    print(json.dumps({'hookSpecificOutput': {
        'hookEventName': 'PreToolUse',
        'additionalContext': '\n'.join(zeilen)}}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)

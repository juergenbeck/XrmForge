#!/usr/bin/env python3
"""PostToolUse / PostToolUseFailure (Bash, PowerShell): nennt am Fehlerbild die passende System-Notiz.

Entscheid: decisions/ADR-2026-10-08-130604-system-notizen-auffinden-per-warnendem-hinweis-hook.md,
Rollout in alle Repos: Nachtrag vom 08.12.2026 in ADR-2026-11-08-133026 (Repo claudecode).

**Single Source** ist die Vorlage `werkzeuge/hook-sync/templates/python/nenne-system-notiz.py` im
Repo claudecode; der Generator `Sync-UmlautTriggers.ps1` rollt sie nach `.claude/hooks/` jedes Repos
mit Python-Kette aus. Die Kopien dort nicht von Hand ändern.

**Wo die Notizen liegen.** Hat das eigene Repo `system-notizen/symptome.json`, gilt sie (claudecode
selbst). Sonst sucht der Hook den claudecode-Klon: Ziel des Symlinks `~/.claude/hook-templates`
(drei Ebenen darüber), dann `~/source/repo/claudecode`, dann `~/Documents/claudecode`. Findet er
keinen, schweigt er. Kommen die Notizen aus dem Klon, nennt der Hinweis am Ende ihren Ort.

**Das Problem.** Unter `system-notizen/` liegen gelöste Probleme, die im Moment des Problems
niemand findet (gemessen am 08.10.2026: 13 von 134 Notizen je einmal gelesen, in 1.362 Sitzungen).
Dieser Hook liest nach jedem Shell-Aufruf Befehlstext und Ausgabe, vergleicht sie mit den
Signaturen aus `system-notizen/symptome.json` und nennt bei einem Treffer Notiz und Hinweis als
`additionalContext`.

**Gestaltunabhängig.** Wie die Oberfläche das Ergebnis eines Aufrufs übergibt (`tool_response` als
Objekt mit `stdout`/`stderr`, als Zeichenkette, als Liste von Textblöcken, oder der Fehlertext im
Feld `error`), wird nicht vorausgesetzt: Durchsucht wird alles, was in der Eingabe nicht zum
bekannten Umschlag gehört (`UMSCHLAG`), und zwar zweifach, als Folge aller enthaltenen
Zeichenketten und als JSON-Text des ganzen Werts.

**Er blockt nie.** Jeder Fehler endet mit Exit 0 und leerer Standardausgabe; eine Entscheidung
(`decision`, `permissionDecision`) gibt er nie aus. Je Sitzung wird jede Signatur höchstens einmal
genannt (seit 08.11.2026, ADR-2026-11-08-133026; eine Notiz mit mehreren Signaturen kann also
mehrmals erscheinen); der Merkzettel liegt im Temp-Verzeichnis des Rechners.

Aufrufe:
  (ohne Schalter)   Hook-Betrieb: Eingabe als JSON auf der Standardeingabe.
  --kontrolle       prüft die Signaturdatei: jede Notiz vorhanden, jedes Muster übersetzbar.
                    Exit 0 sauber, 1 Abweichung, 2 konnte nicht prüfen (Datei fehlt, kein JSON).
  --selbstprobe     Fälle an der Fixtur, Sollwerte von Hand. Exit 0 bestanden, 1 Abweichung,
                    2 konnte nicht prüfen. Berührt weder die echte symptome.json noch echte
                    Merkzettel.
  --symptome <pfad>, --notizen <ordner>, --merkordner <ordner>
                    andere Signaturdatei, anderer Notizordner (nur --kontrolle), anderer
                    Merkzettel-Ordner. Für Prüfungen; die Verdrahtung nutzt sie nicht.

Felder eines Eintrags in der Signaturdatei: `notiz`, `hinweis`, `beleg`, dazu `befehl` und/oder
`ausgabe` (reguläre Ausdrücke; stehen beide da, müssen beide treffen), wahlweise `befehl_nicht`
(Ausschlussmuster auf den Befehlstext), `plattform`, `weitere_notizen`, `kennung`. Ein
Ausgabemuster gilt nur der Ausgabe, nie dem Befehlstext. Ohne `tool_name` Bash oder PowerShell
bleibt der Hook stumm.

Die Trefferfunktion `pruefe_eingabe` ist die eine Stelle, an der entschieden wird, ob eine
Signatur trifft. Das Wiedergabe-Werkzeug des Vorgangs lädt dieses Modul und ruft sie auf, statt
sie nachzubauen.
"""
import json
import os
import re
import sys

HIER = os.path.dirname(os.path.abspath(__file__))


def repo_wurzel(ordner):
    """Repo-Wurzel zum Ort dieser Datei: die Vorlage liegt unter
    `werkzeuge/hook-sync/templates/python/`, die ausgerollte Kopie unter `.claude/hooks/`."""
    teile = os.path.normpath(ordner).split(os.sep)
    if [t.lower() for t in teile[-4:]] == ['werkzeuge', 'hook-sync', 'templates', 'python']:
        return os.path.abspath(os.path.join(ordner, '..', '..', '..', '..'))
    return os.path.abspath(os.path.join(ordner, '..', '..'))


REPO = repo_wurzel(HIER)
EIGENE_SYMPTOME = os.path.join(REPO, 'system-notizen', 'symptome.json')
TEIL_FIXTUR = ('werkzeuge', 'hook-sync', 'fixturen', 'nenne-system-notiz')


def klon_kandidaten():
    """Orte, an denen der claudecode-Klon liegen kann, in Suchreihenfolge."""
    heim = os.path.expanduser('~')
    orte = []
    vorlagen = os.path.join(heim, '.claude', 'hook-templates')
    if os.path.islink(vorlagen):
        try:
            ziel = os.path.realpath(vorlagen)
            orte.append(os.path.abspath(os.path.join(ziel, '..', '..', '..')))
        except Exception:
            pass
    orte.append(os.path.join(heim, 'source', 'repo', 'claudecode'))
    orte.append(os.path.join(heim, 'Documents', 'claudecode'))
    return orte


def notizquelle():
    """Liefert (Signaturdatei, Notizordner, Ort für die Hinweiszeile oder None).

    Das eigene Repo geht vor; dann der erste Klon mit `system-notizen/symptome.json`. Ohne Fund
    (None, None, None): der Hook schweigt.
    """
    if os.path.isfile(EIGENE_SYMPTOME):
        return EIGENE_SYMPTOME, os.path.dirname(EIGENE_SYMPTOME), None
    for klon in klon_kandidaten():
        datei = os.path.join(klon, 'system-notizen', 'symptome.json')
        if os.path.isfile(datei):
            ordner = os.path.dirname(datei)
            return datei, ordner, ordner.replace('\\', '/')
    return None, None, None


def fixtur_ordner():
    """Fixtur der Selbstprobe: neben der Vorlage, im eigenen Repo oder im gefundenen Klon."""
    kandidaten = [os.path.abspath(os.path.join(HIER, '..', '..', 'fixturen', 'nenne-system-notiz')),
                  os.path.join(REPO, *TEIL_FIXTUR)]
    kandidaten += [os.path.join(k, *TEIL_FIXTUR) for k in klon_kandidaten()]
    for ordner in kandidaten:
        if os.path.isdir(ordner):
            return ordner
    return kandidaten[0]


HOOKNAME = 'nenne-system-notiz'
WERKZEUGE = ('Bash', 'PowerShell')
BELEGE = ('bestand', 'wortlaut-der-notiz')
# Was in der Hook-Eingabe nicht Ergebnis des Aufrufs ist. Alles andere wird durchsucht.
UMSCHLAG = ('tool_input', 'tool_name', 'tool_use_id', 'session_id', 'transcript_path', 'cwd',
            'hook_event_name', 'permission_mode', 'agent_id', 'agent_type')
# Die Muster laufen bei jedem Shell-Aufruf. Durchsucht werden von jedem Text nur Anfang und Ende.
KOPF = 20000
ENDE = 20000


def stutze(text):
    if len(text) <= KOPF + ENDE:
        return text
    return text[:KOPF] + '\n[...]\n' + text[-ENDE:]


def zeichenketten(wert):
    """Alle Zeichenketten eines beliebig geschachtelten Werts, in Lesereihenfolge."""
    if isinstance(wert, str):
        yield wert
    elif isinstance(wert, dict):
        for v in wert.values():
            yield from zeichenketten(v)
    elif isinstance(wert, (list, tuple)):
        for v in wert:
            yield from zeichenketten(v)


def texte(eingabe):
    """Liefert (befehl, ausgabe) einer Hook-Eingabe, beide gekürzt.

    Die Ausgabe besteht aus zwei Teilen: den Zeichenketten des Ergebnisses im Klartext (dort
    stehen echte Zeilenumbrüche) und dem JSON-Text des ganzen Ergebnisses (dort steht auch, was
    keine Zeichenkette ist). Ein Muster darf in jedem der beiden Teile treffen.
    """
    if not isinstance(eingabe, dict):
        return '', ''
    werkzeugeingabe = eingabe.get('tool_input')
    befehl = ''
    if isinstance(werkzeugeingabe, dict):
        befehl = werkzeugeingabe.get('command') or ''
    if not isinstance(befehl, str):
        befehl = str(befehl)
    ergebnis = {k: v for k, v in eingabe.items() if k not in UMSCHLAG and v is not None}
    if not ergebnis:
        return stutze(befehl), ''
    klartext = '\n'.join(zeichenketten(ergebnis))
    try:
        gesamt = json.dumps(ergebnis, ensure_ascii=False, default=str)
    except Exception:
        gesamt = ''
    return stutze(befehl), stutze(klartext) + '\n' + stutze(gesamt)


def kompiliere(eintrag):
    """Macht aus einem Eintrag der Signaturdatei eine Signatur mit übersetzten Mustern.

    Wirft ValueError mit dem Grund, wenn der Eintrag unbrauchbar ist.
    """
    if not isinstance(eintrag, dict):
        raise ValueError('Eintrag ist kein Objekt')
    notiz = eintrag.get('notiz')
    if not isinstance(notiz, str) or not notiz.strip():
        raise ValueError('Feld notiz fehlt')
    if '/' in notiz or '\\' in notiz:
        raise ValueError('notiz ist ein Dateiname, kein Pfad: %s' % notiz)
    hinweis = eintrag.get('hinweis')
    if not isinstance(hinweis, str) or not hinweis.strip():
        raise ValueError('Feld hinweis fehlt bei %s' % notiz)
    muster = {}
    for feld in ('befehl', 'ausgabe', 'befehl_nicht'):
        roh = eintrag.get(feld)
        if roh is None:
            muster[feld] = None
            continue
        if not isinstance(roh, str) or not roh:
            raise ValueError('Feld %s ist leer bei %s' % (feld, notiz))
        try:
            muster[feld] = re.compile(roh)
        except re.error as fehler:
            raise ValueError('Muster %s bei %s nicht übersetzbar: %s' % (feld, notiz, fehler))
    if muster['befehl'] is None and muster['ausgabe'] is None:
        raise ValueError('weder befehl noch ausgabe bei %s' % notiz)
    weitere = eintrag.get('weitere_notizen') or []
    if not isinstance(weitere, list) or not all(isinstance(w, str) for w in weitere):
        raise ValueError('weitere_notizen ist keine Liste von Dateinamen bei %s' % notiz)
    plattform = eintrag.get('plattform')
    if plattform is not None and not (isinstance(plattform, str) and plattform):
        raise ValueError('plattform ist kein Text (etwa "win32") bei %s' % notiz)
    return {'notiz': notiz, 'hinweis': hinweis.strip(), 'befehl': muster['befehl'],
            'ausgabe': muster['ausgabe'], 'befehl_nicht': muster['befehl_nicht'],
            'weitere_notizen': weitere,
            'beleg': eintrag.get('beleg'), 'kennung': eintrag.get('kennung') or notiz,
            'plattform': plattform, 'roh': eintrag}


def lies_liste(pfad):
    """Liest die Signaturdatei und liefert die rohen Einträge. Wirft bei jedem Lesefehler."""
    with open(pfad, encoding='utf-8-sig') as datei:
        daten = json.load(datei)
    if isinstance(daten, dict):
        daten = daten.get('signaturen')
    if not isinstance(daten, list):
        raise ValueError('die Signaturdatei enthält keine Liste von Einträgen')
    return daten


def lade_signaturen(pfad):
    """Für den Hook-Betrieb: unbrauchbare Einträge werden übergangen, nicht gemeldet."""
    signaturen = []
    for eintrag in lies_liste(pfad):
        try:
            signaturen.append(kompiliere(eintrag))
        except ValueError:
            continue
    return signaturen


def pruefe_eingabe(signaturen, eingabe, plattform=None):
    """DIE Trefferfunktion. Liefert (befehl, ausgabe, treffer).

    treffer ist eine Liste von (signatur, fund_im_befehl, fund_in_der_ausgabe); ein Fund ist ein
    re.Match oder None, wenn die Signatur für diesen Teil kein Muster hat. Eine Signatur mit
    beiden Mustern trifft nur, wenn beide treffen. Trägt eine Signatur das Feld `plattform`
    (Anfang von sys.platform, etwa "win32"), gilt sie nur auf dieser Plattform: Eine Falle der
    Git Bash unter Windows ist auf dem Mac keine, und am Befehlstext allein ist das nicht zu sehen.
    """
    plattform = sys.platform if plattform is None else plattform
    befehl, ausgabe = texte(eingabe)
    treffer = []
    for signatur in signaturen:
        if signatur.get('plattform') and not plattform.startswith(signatur['plattform']):
            continue
        fund_befehl = fund_ausgabe = None
        # Ausschlussmuster: trifft es den Befehlstext, gilt die Signatur für diesen Aufruf nicht.
        if signatur.get('befehl_nicht') is not None and signatur['befehl_nicht'].search(befehl):
            continue
        if signatur['befehl'] is not None:
            fund_befehl = signatur['befehl'].search(befehl)
            if not fund_befehl:
                continue
        if signatur['ausgabe'] is not None:
            fund_ausgabe = signatur['ausgabe'].search(ausgabe)
            if not fund_ausgabe:
                continue
        treffer.append((signatur, fund_befehl, fund_ausgabe))
    return befehl, ausgabe, treffer


# ---------------------------------------------------------------- Merkzettel

def merkordner_standard():
    import tempfile
    return os.path.join(tempfile.gettempdir(), 'claude-notiz-hinweise')


def merkdatei(merkordner, sitzung):
    return os.path.join(merkordner, re.sub(r'[^A-Za-z0-9_.-]', '_', sitzung)[:120] + '.json')


MERKFASSUNG = 2


def schon_genannt(merkordner, sitzung):
    """Kennungen der Signaturen, die in dieser Sitzung schon genannt sind (ADR-2026-11-08-133026).

    Bis zum 08.11.2026 war der Merkzettel eine Liste von Notiznamen. Eine solche Datei gilt als
    leer, damit ein alter Eintrag keine Signatur verschluckt, die damals gar nicht genannt war.
    """
    try:
        with open(merkdatei(merkordner, sitzung), encoding='utf-8') as datei:
            daten = json.load(datei)
        if not isinstance(daten, dict) or daten.get('fassung') != MERKFASSUNG:
            return set()
        kennungen = daten.get('signaturen')
        return set(k for k in kennungen if isinstance(k, str)) if isinstance(kennungen, list) \
            else set()
    except Exception:
        return set()


def merke(merkordner, sitzung, genannt):
    try:
        os.makedirs(merkordner, exist_ok=True)
        ziel = merkdatei(merkordner, sitzung)
        neben = '%s.%d.tmp' % (ziel, os.getpid())
        with open(neben, 'w', encoding='utf-8') as datei:
            json.dump({'fassung': MERKFASSUNG, 'signaturen': sorted(genannt)}, datei,
                      ensure_ascii=False)
        os.replace(neben, ziel)
    except Exception:
        pass


# ---------------------------------------------------------------- Hook-Betrieb

def hinweistext(signaturen, ort=None):
    """Je Notiz ein Block: zuerst die Hinweiszeile jeder getroffenen Signatur (das Gegenmittel),
    danach die Notiz als Fundstelle für Einzelheiten (ADR-2026-11-08-133026, Entscheidung 2).

    Die Kennzeile und die Zeile `  system-notizen/<datei>` bleiben in ihrer Form, weil das
    Zählwerk `wirkung.py` Hinweise und Nennungen an ihnen erkennt.
    """
    zeilen = ['SYSTEM-NOTIZ zum Fehlerbild dieses Aufrufs (Hook %s)' % HOOKNAME]
    bloecke = {}
    for signatur in signaturen:
        bloecke.setdefault(signatur['notiz'], []).append(signatur)
    for notiz, gruppe in bloecke.items():
        zeilen.append('')
        for signatur in gruppe:
            zeilen.append('  %s' % signatur['hinweis'])
        zeilen.append('  system-notizen/%s' % notiz)
        weitere = []
        for signatur in gruppe:
            weitere += [w for w in signatur['weitere_notizen'] if w not in weitere]
        if weitere:
            zeilen.append('    Zum selben Thema: %s' % ', '.join(
                'system-notizen/%s' % w for w in weitere))
    zeilen += [
        '',
        'Diese Meldung sieht nur Claude, nicht der Anwender. Sie stammt aus einem Muster am',
        'Befehlstext oder an der Ausgabe und ist ein Hinweis, kein Urteil. Vor der Wiederholung',
        'das Gegenmittel aus der ersten Zeile anwenden; die Notiz hat Einzelheiten und Sackgassen.',
        'Je Sitzung wird jedes Fehlerbild nur einmal genannt.',
    ]
    if ort:
        zeilen.append('Die genannten Notizen liegen im claudecode-Klon unter %s/ (dort lesen); '
                      'relative Pfade in Hinweis und Notiz gelten von dessen Wurzel aus.' % ort)
    return '\n'.join(zeilen)


def antwort(roh, symptome, merkordner, ort=None):
    """Hook-Kern: aus den Bytes der Standardeingabe wird der Ausgabetext oder ''.

    Wirft nie absichtlich; der Aufrufer fängt trotzdem alles ab.
    """
    if not roh or not roh.strip():
        return ''
    # Binär gelesen und als UTF-8 dekodiert: Pipes liefern unter Windows sonst cp1252.
    eingabe = json.loads(roh.decode('utf-8', errors='replace'))
    if not isinstance(eingabe, dict):
        return ''
    # Ohne Werkzeugnamen ist nicht belegt, dass es ein Shell-Aufruf war: stumm.
    if eingabe.get('tool_name') not in WERKZEUGE:
        return ''
    signaturen = lade_signaturen(symptome)
    if not signaturen:
        return ''
    _, _, treffer = pruefe_eingabe(signaturen, eingabe)
    if not treffer:
        return ''
    sitzung = eingabe.get('session_id')
    sitzung = sitzung if isinstance(sitzung, str) and sitzung.strip() else None
    genannt = schon_genannt(merkordner, sitzung) if sitzung else set()
    neu, gesehen = [], set()
    for signatur, _, _ in treffer:
        if signatur['kennung'] in genannt or signatur['kennung'] in gesehen:
            continue
        gesehen.add(signatur['kennung'])
        neu.append(signatur)
    if not neu:
        return ''
    if sitzung:
        merke(merkordner, sitzung, genannt | gesehen)
    ereignis = eingabe.get('hook_event_name')
    if not isinstance(ereignis, str) or not ereignis:
        ereignis = 'PostToolUse'
    return json.dumps({'hookSpecificOutput': {
        'hookEventName': ereignis,
        'additionalContext': hinweistext(neu, ort)}}, ensure_ascii=False)


def hook(symptome, merkordner):
    """Hook-Betrieb. Ohne ausdrückliche Signaturdatei gilt `notizquelle()`."""
    try:
        roh = sys.stdin.buffer.read()
        ort = None
        if symptome is None:
            symptome, _, ort = notizquelle()
            if symptome is None:
                return 0
        text = antwort(roh, symptome, merkordner or merkordner_standard(), ort)
        if text:
            sys.stdout.buffer.write(text.encode('utf-8') + b'\n')
            sys.stdout.buffer.flush()
    except Exception:
        pass
    return 0


# ---------------------------------------------------------------- --kontrolle

def kontrolliere(symptome, notizen):
    """Prüft die Signaturdatei. Liefert den Exitcode und druckt Befunde."""
    if not os.path.isfile(symptome):
        print('NICHT PRÜFBAR: die Signaturdatei fehlt: %s. Exit 2.' % symptome)
        return 2
    if not os.path.isdir(notizen):
        print('NICHT PRÜFBAR: der Notizordner fehlt: %s. Exit 2.' % notizen)
        return 2
    try:
        liste = lies_liste(symptome)
    except Exception as fehler:
        print('NICHT PRÜFBAR: die Signaturdatei ist nicht lesbar (%s: %s). Exit 2.'
              % (type(fehler).__name__, fehler))
        return 2
    befunde, nur_befehl, gesehen = [], 0, {}
    for nummer, eintrag in enumerate(liste, 1):
        try:
            signatur = kompiliere(eintrag)
        except ValueError as fehler:
            befunde.append('Eintrag %d: %s' % (nummer, fehler))
            continue
        for name in [signatur['notiz']] + signatur['weitere_notizen']:
            if not os.path.isfile(os.path.join(notizen, name)):
                befunde.append('Eintrag %d: Notiz fehlt unter %s: %s'
                               % (nummer, os.path.basename(notizen), name))
        if signatur['beleg'] not in BELEGE:
            befunde.append('Eintrag %d (%s): beleg muss eines von %s sein, ist %r'
                           % (nummer, signatur['notiz'], ', '.join(BELEGE), signatur['beleg']))
        if signatur['kennung'] in gesehen:
            befunde.append('Eintrag %d: Kennung %s steht schon in Eintrag %d'
                           % (nummer, signatur['kennung'], gesehen[signatur['kennung']]))
        gesehen[signatur['kennung']] = nummer
        nur_befehl += signatur['ausgabe'] is None
    for befund in befunde:
        print('  BEFUND %s' % befund)
    if befunde:
        print('Signaturdatei mit %d Befund(en) in %d Einträgen: %s. Exit 1.'
              % (len(befunde), len(liste), symptome))
        return 1
    print('Signaturdatei sauber: %s, %d Einträge, davon %d nur am Befehlstext; jede Notiz '
          'vorhanden unter %s, jedes Muster übersetzbar. Exit 0.'
          % (symptome, len(liste), nur_befehl, notizen))
    return 0


# ---------------------------------------------------------------- --selbstprobe

class NichtPruefbar(Exception):
    pass


def selbstprobe():
    """Fährt den Hook als eigenen Prozess gegen die Fixtur.

    Jeder Fall startet `python -B <diese datei> --symptome <fixtur> --merkordner <temporär>` und
    gibt ihm die Eingabe als Bytes auf die Standardeingabe; geprüft werden Exitcode und
    Standardausgabe des echten Aufrufs. Die Sollwerte stehen hier von Hand: Sie sind an den
    Mustern in symptome-probe.json und an den Texten in eingaben.json der Fixtur abgelesen
    (werkzeuge/hook-sync/fixturen/nenne-system-notiz/, dort LIESMICH.md), nicht mit diesem Werkzeug erzeugt.
    """
    import shutil
    import subprocess
    import tempfile

    FIXTUR = fixtur_ordner()
    probe = os.path.join(FIXTUR, 'symptome-probe.json')
    kaputt = os.path.join(FIXTUR, 'symptome-kein-json.json')
    falsch = os.path.join(FIXTUR, 'symptome-falsche-gestalt.json')
    fehlend = os.path.join(FIXTUR, 'symptome-gibt-es-nicht.json')
    notiz_fehlt = os.path.join(FIXTUR, 'symptome-notiz-fehlt.json')
    fixturnotizen = os.path.join(FIXTUR, 'notizen')
    eingaben_pfad = os.path.join(FIXTUR, 'eingaben.json')
    for pfad in (probe, kaputt, falsch, notiz_fehlt, eingaben_pfad):
        if not os.path.isfile(pfad):
            raise NichtPruefbar('Fixtur-Datei fehlt: %s' % pfad)
    if os.path.exists(fehlend):
        raise NichtPruefbar('Fixtur beschädigt, diese Datei darf es nicht geben: %s' % fehlend)
    try:
        with open(eingaben_pfad, encoding='utf-8') as datei:
            eingaben = json.load(datei)
    except Exception as fehler:
        raise NichtPruefbar('Fixtur-Eingaben nicht lesbar: %s' % fehler)

    arbeit = tempfile.mkdtemp(prefix='nenne-system-notiz-probe-')
    merk = os.path.join(arbeit, 'merkzettel')

    def lauf(roh, symptome=probe, zusatz=()):
        try:
            p = subprocess.run(
                [sys.executable, '-B', os.path.abspath(__file__), '--symptome', symptome,
                 '--merkordner', merk] + list(zusatz),
                input=roh, capture_output=True, timeout=60)
        except Exception as fehler:
            raise NichtPruefbar('der Hook ließ sich nicht starten: %s' % fehler)
        return p.returncode, p.stdout.decode('utf-8', errors='replace')

    def eingabe(name, sitzung='egal', **felder):
        if name not in eingaben:
            raise NichtPruefbar('Fixtur-Eingabe fehlt: %s' % name)
        daten = dict(eingaben[name])
        if sitzung is not None:
            daten['session_id'] = sitzung
        daten.update(felder)
        return json.dumps(daten, ensure_ascii=False).encode('utf-8')

    def gemeldet(roh, **kw):
        """Liefert (exit, sortierte Liste der genannten Notizen, Ereignisname, Rohtext)."""
        code, aus = lauf(roh, **kw)
        if not aus.strip():
            return code, [], None, aus
        try:
            daten = json.loads(aus)
            kontext = daten['hookSpecificOutput']['additionalContext']
            ereignis = daten['hookSpecificOutput']['hookEventName']
        except Exception:
            return code, ['<keine gültige Hook-Ausgabe>'], None, aus
        if 'decision' in aus or 'permissionDecision' in aus:
            return code, ['<Ausgabe trägt eine Entscheidung>'], ereignis, aus
        return code, sorted(set(re.findall(r'^  system-notizen/(\S+)$', kontext, re.M))), \
            ereignis, aus

    A, H, B, U = 'probe-ausgabe.md', 'probe-heredoc.md', 'probe-befehl.md', 'probe-umlaut.md'
    ergebnisse = []

    def fall(kennung, sinn, ist, soll):
        ergebnisse.append(ist == soll)
        print('  Fall (%s) %s: %s' % (kennung, sinn, 'bestanden' if ist == soll
                                      else 'ABWEICHUNG, Ist %r, Soll %r' % (ist, soll)))

    try:
        # --- Kriterium 1
        r = gemeldet(eingabe('ausgabe-bekannt', 's1'))
        fall('1a', 'Ausgabe mit bekanntem Fehlerbild (tool_response.stdout) nennt die Notiz, '
                   'Ereignis PostToolUse', r[:3], (0, [A], 'PostToolUse'))
        fall('1b', 'der Hinweistext nennt den Hook, den Hinweissatz, die Dublette und sagt, dass '
                   'nur Claude ihn sieht',
             all(t in r[3] for t in ('Hook nenne-system-notiz', 'Probehinweis Ausgabe.',
                                     'system-notizen/probe-dublette.md',
                                     'sieht nur Claude, nicht der Anwender')), True)
        fall('1c', 'Grauzone: dieselben Wörter ohne die Fehlernummer und als Prosa: stumm',
             gemeldet(eingabe('grauzone-nah', 's1g'))[:2], (0, []))
        fall('1d', 'Befehls- und Ausgabemuster, beide treffen (das Ausgabemuster verlangt echte '
                   'Zeilenumbrüche, trifft also nur im Klartext, nicht im JSON-Text): genannt',
             gemeldet(eingabe('heredoc-beides', 's2'))[:2], (0, [H]))
        fall('1e', 'Befehls- und Ausgabemuster, nur der Befehl trifft (Heredoc läuft durch): stumm',
             gemeldet(eingabe('heredoc-nur-befehl', 's3'))[:2], (0, []))
        fall('1f', 'Befehls- und Ausgabemuster, nur die Ausgabe trifft (Syntaxfehler aus einer '
                   'Pipe ohne Heredoc): stumm',
             gemeldet(eingabe('heredoc-nur-ausgabe', 's4'))[:2], (0, []))
        fall('1g', 'derselbe Treffer in derselben Sitzung zum zweiten Mal: stumm',
             gemeldet(eingabe('ausgabe-bekannt', 's1'))[:2], (0, []))
        fall('1h', 'derselbe Treffer in einer anderen Sitzung: genannt',
             gemeldet(eingabe('ausgabe-bekannt', 's5'))[:2], (0, [A]))
        r = gemeldet(eingabe('fehlschlag-error', 's6'))
        fall('1i', 'PostToolUseFailure mit dem Fehlertext im Feld error: genannt, Ereignis '
                   'PostToolUseFailure', r[:3], (0, [A], 'PostToolUseFailure'))
        fall('1j', 'tool_response als bloße Zeichenkette: genannt',
             gemeldet(eingabe('antwort-als-text', 's7'))[:2], (0, [A]))
        fall('1k', 'tool_response als Liste von Textblöcken (content[].text): genannt',
             gemeldet(eingabe('antwort-als-bloecke', 's8'))[:2], (0, [A]))
        fall('1l', 'Fehlertext unter einem unbekannten Feldnamen in unbekannter Tiefe: genannt',
             gemeldet(eingabe('antwort-unbekannte-gestalt', 's9'))[:2], (0, [A]))
        fall('1m', 'Signatur nur am Befehlstext, Ergebnis leer: genannt',
             gemeldet(eingabe('nur-befehl', 's10'))[:2], (0, [B]))
        fall('1n', 'Grauzone: das Befehlsmuster steht nur in der Ausgabe, nicht im Befehl: stumm',
             gemeldet(eingabe('befehlsmuster-nur-in-ausgabe', 's11'))[:2], (0, []))
        fall('1o', 'Umlaute in Muster und Ausgabe (Standardeingabe als UTF-8-Bytes): genannt',
             gemeldet(eingabe('umlaut', 's12'))[:2], (0, [U]))
        fall('1p', 'ohne session_id wird nicht gemerkt: zweimal hintereinander genannt',
             (gemeldet(eingabe('ausgabe-bekannt', None))[:2],
              gemeldet(eingabe('ausgabe-bekannt', None))[:2]), ((0, [A]), (0, [A])))
        fall('1q', 'zwei Signaturen treffen im selben Aufruf: beide genannt',
             gemeldet(eingabe('zwei-treffer', 's13'))[:2], (0, sorted([A, B])))
        fall('1r', 'danach trifft in derselben Sitzung eine der beiden erneut: stumm',
             gemeldet(eingabe('nur-befehl', 's13'))[:2], (0, []))
        fall('1s', 'anderes Werkzeug (Read) mit demselben Text: stumm',
             gemeldet(eingabe('ausgabe-bekannt', 's14', tool_name='Read'))[:2], (0, []))
        fall('1t', 'PowerShell statt Bash: genannt',
             gemeldet(eingabe('ausgabe-bekannt', 's15', tool_name='PowerShell'))[:2], (0, [A]))
        lang = dict(eingaben['ausgabe-bekannt'])
        fehlerzeile = lang['tool_response']['stdout']
        lang['session_id'] = 's16'
        lang['tool_response'] = {'stdout': 'x' * 150000 + '\n' + fehlerzeile, 'stderr': ''}
        fall('1u', 'Fehlerbild am Ende von 150.000 Zeichen Ausgabe: genannt',
             gemeldet(json.dumps(lang).encode('utf-8'))[:2], (0, [A]))
        lang['session_id'] = 's17'
        lang['tool_response'] = {'stdout': 'x' * 75000 + '\n' + fehlerzeile + '\n' + 'x' * 75000,
                                 'stderr': ''}
        fall('1y', 'Grauzone: der Fehlertext steht nur im Befehl (ein grep danach), die Ausgabe '
                   'ist leer; ein Ausgabemuster gilt nur der Ausgabe: stumm',
             gemeldet(eingabe('fehlertext-nur-im-befehl', 's29'))[:2], (0, []))
        fall('1z', 'Merkzettel sammelt über mehrere Notizen: in einer Sitzung erst A, dann B, '
                   'dann wieder A; der dritte Aufruf bleibt stumm',
             (gemeldet(eingabe('ausgabe-bekannt', 's30'))[:2],
              gemeldet(eingabe('nur-befehl', 's30'))[:2],
              gemeldet(eingabe('ausgabe-bekannt', 's30'))[:2]), ((0, [A]), (0, [B]), (0, [])))
        r = gemeldet(eingabe('zwei-signaturen-eine-notiz', 's31'))
        try:
            zeilen_a = re.findall(r'^  system-notizen/(\S+)$', json.loads(r[3])[
                'hookSpecificOutput']['additionalContext'], re.M)
        except Exception:
            zeilen_a = ['<keine gültige Hook-Ausgabe>']
        fall('1aa', 'zwei Signaturen treffen im selben Aufruf dieselbe Notiz: sie steht genau '
                    'einmal im Hinweistext (Zeilen gezählt, nicht als Menge)',
             (r[0], zeilen_a), (0, [A]))
        fall('1ad', 'Merkzettel je Signatur: in einer Sitzung trifft erst p-ausgabe, dann nur die '
                    'zweite Signatur derselben Notiz; beide werden genannt',
             (gemeldet(eingabe('ausgabe-bekannt', 's40'))[:2],
              gemeldet(eingabe('nur-doppelwerkzeug', 's40'))[:2]), ((0, [A]), (0, [A])))
        fall('1ae', 'dieselbe zweite Signatur in derselben Sitzung noch einmal: stumm',
             gemeldet(eingabe('nur-doppelwerkzeug', 's40'))[:2], (0, []))
        os.makedirs(merk, exist_ok=True)
        with open(merkdatei(merk, 's41'), 'w', encoding='utf-8') as alt_merk:
            json.dump([A, 'p-ausgabe'], alt_merk)
        fall('1af', 'Grauzone: ein Merkzettel der alten Fassung (Liste) gilt als leer, auch wenn '
                    'ein Eintrag wie eine Kennung aussieht; die Signatur wird trotzdem genannt',
             gemeldet(eingabe('ausgabe-bekannt', 's41'))[:2], (0, [A]))
        r = gemeldet(eingabe('zwei-signaturen-eine-notiz', 's42'))
        try:
            kontext = json.loads(r[3])['hookSpecificOutput']['additionalContext'].split('\n')
        except Exception:
            kontext = []
        eingezogen = [z for z in kontext if z.startswith('  ') and not z.startswith('    ')]
        fall('1ag', 'Hinweistext: zwei Signaturen derselben Notiz im selben Aufruf stehen als zwei '
                    'Hinweiszeilen vor der einen Notizzeile; die Kennzeile ist unverändert, der '
                    'Schlusssatz nennt das Gegenmittel',
             (len(eingezogen), eingezogen[-1:] == ['  system-notizen/%s' % A],
              kontext[:1] == ['SYSTEM-NOTIZ zum Fehlerbild dieses Aufrufs (Hook nenne-system-notiz)'],
              'Vor der Wiederholung' in r[3] and 'Die Notiz lesen, bevor' not in r[3]),
             (3, True, True, True))
        fall('1ab', 'Ausschlussmuster befehl_nicht trifft den Befehl: stumm; derselbe Befehl ohne '
                    'das ausschließende Wort: genannt',
             (gemeldet(eingabe('befehl-nicht-greift', 's32'))[:2],
              gemeldet(eingabe('befehl-nicht-frei', 's33'))[:2]),
             ((0, []), (0, ['probe-nicht.md'])))
        fall('1ac', 'Eingabe ohne tool_name, sonst wie 1a: stumm',
             gemeldet(eingabe('ohne-werkzeugname', 's34'))[:2], (0, []))
        fall('1x', 'das Fehlerbild steht in keiner Zeichenkette, nur im JSON-Text des Ergebnisses '
                   '(eine Zahl): genannt',
             gemeldet(eingabe('nur-im-json-text', 's22'))[:2], (0, ['probe-json.md']))
        fall('1w', 'Signatur mit plattform, die nicht die laufende ist: stumm; dieselbe Signatur '
                   'ohne das Feld (Kontrolle, anderer Befehl): genannt',
             (gemeldet(eingabe('fremde-plattform', 's18'))[:2],
              gemeldet(eingabe('nur-befehl', 's19'))[:2]), ((0, []), (0, [B])))
        fall('1v', 'benannte Grenze: Fehlerbild nur in der Mitte von 150.000 Zeichen, außerhalb '
                   'der durchsuchten %d plus %d Zeichen: stumm' % (KOPF, ENDE),
             gemeldet(json.dumps(lang).encode('utf-8'))[:2], (0, []))
        # --- Kriterium 2
        gut = eingabe('ausgabe-bekannt', 's20')
        fall('2a', 'kaputtes JSON auf der Standardeingabe: Exit 0, leere Ausgabe',
             lauf(b'{"tool_name": "Bash", kaputt')[:2], (0, ''))
        fall('2b', 'leere Standardeingabe: Exit 0, leere Ausgabe', lauf(b''), (0, ''))
        fall('2c', 'fehlende Signaturdatei bei einer Eingabe, die sonst träfe: Exit 0, leere '
                   'Ausgabe', lauf(gut, symptome=fehlend), (0, ''))
        fall('2d', 'Signaturdatei ist kein JSON: Exit 0, leere Ausgabe',
             lauf(gut, symptome=kaputt), (0, ''))
        fall('2e', 'Signaturdatei ist JSON, aber keine Liste: Exit 0, leere Ausgabe',
             lauf(gut, symptome=falsch), (0, ''))
        fall('2f', 'Positivkontrolle zu 2c bis 2e: dieselbe Eingabe mit der Probe-Signaturdatei '
                   'wird genannt', gemeldet(gut)[:2], (0, [A]))
        fall('2g', 'Standardeingabe ist JSON, aber kein Objekt: Exit 0, leere Ausgabe',
             lauf(b'[1, 2, 3]'), (0, ''))
        fall('2h', 'ein Eintrag mit unübersetzbarem Muster wird übergangen, die übrigen gelten '
                   '(die Probe-Signaturdatei trägt einen solchen)',
             gemeldet(eingabe('kaputtes-muster-daneben', 's21'))[:2], (0, [U]))
        # --- Kriterium 3
        code, aus = lauf(b'', symptome=notiz_fehlt, zusatz=['--kontrolle', '--notizen', fixturnotizen])
        fall('3a', '--kontrolle an einer Signatur, die auf eine fehlende Notiz zeigt: Exit 1 und der '
                   'Dateiname steht im Befund', (code, 'gibt-es-nicht.md' in aus), (1, True))
        code, aus = lauf(b'', symptome=probe, zusatz=['--kontrolle', '--notizen', fixturnotizen])
        fall('3b', '--kontrolle an der Probe-Signaturdatei (ein unübersetzbares Muster): Exit 1',
             (code, 'nicht übersetzbar' in aus), (1, True))
        code, aus = lauf(b'', symptome=os.path.join(FIXTUR, 'symptome-sauber.json'),
                         zusatz=['--kontrolle', '--notizen', fixturnotizen])
        fall('3c', '--kontrolle an einer sauberen Signaturdatei: Exit 0', code, 0)
        fall('3d', '--kontrolle an fehlender Datei und an Nicht-JSON: Exit 2',
             (lauf(b'', symptome=fehlend, zusatz=['--kontrolle', '--notizen', fixturnotizen])[0],
              lauf(b'', symptome=kaputt, zusatz=['--kontrolle', '--notizen', fixturnotizen])[0]),
             (2, 2))
        # --- Merkzettel
        zettel = sorted(os.listdir(merk)) if os.path.isdir(merk) else []
        fall('4a', 'Merkzettel liegen im eigenen Ordner der Probe, je Sitzung mit Treffer eine '
                   'Datei, keine für stumme Sitzungen',
             zettel, sorted(s + '.json' for s in (
                 's1', 's2', 's5', 's6', 's7', 's8', 's9', 's10', 's12', 's13', 's15', 's16',
                 's19', 's20', 's21', 's22', 's30', 's31', 's33', 's40', 's41', 's42')))
        # --- Rollout: Notizen im claudecode-Klon (Nachtrag 08.12.2026, ADR-2026-11-08-133026)
        def ablegen(ordner):
            os.makedirs(ordner, exist_ok=True)
            shutil.copyfile(probe, os.path.join(ordner, 'symptome.json'))
            for name in os.listdir(fixturnotizen):
                shutil.copyfile(os.path.join(fixturnotizen, name), os.path.join(ordner, name))

        def kopie(repo):
            ziel = os.path.join(repo, '.claude', 'hooks')
            os.makedirs(ziel, exist_ok=True)
            shutil.copyfile(os.path.abspath(__file__), os.path.join(ziel, 'nenne-system-notiz.py'))
            return os.path.join(ziel, 'nenne-system-notiz.py')

        heim_mit = os.path.join(arbeit, 'heim-mit')
        heim_leer = os.path.join(arbeit, 'heim-leer')
        klon_notizen = os.path.join(heim_mit, 'source', 'repo', 'claudecode', 'system-notizen')
        ablegen(klon_notizen)
        os.makedirs(heim_leer, exist_ok=True)
        fremd = kopie(os.path.join(arbeit, 'fremd'))
        eigen = kopie(os.path.join(arbeit, 'eigen'))
        ablegen(os.path.join(arbeit, 'eigen', 'system-notizen'))
        # Das eigene Repo führt p-ausgabe auf eine andere Notiz: 5c erkennt so die Quelle.
        eigene_datei = os.path.join(arbeit, 'eigen', 'system-notizen', 'symptome.json')
        with open(eigene_datei, encoding='utf-8') as datei:
            eigene = json.load(datei)
        for eintrag in (eigene if isinstance(eigene, list) else eigene['signaturen']):
            if eintrag.get('kennung') == 'p-ausgabe':
                eintrag['notiz'] = 'probe-dublette.md'
                eintrag['weitere_notizen'] = []
        with open(eigene_datei, 'w', encoding='utf-8') as datei:
            json.dump(eigene, datei, ensure_ascii=False)
        merk_klon = os.path.join(arbeit, 'merkzettel-klon')

        def lauf_kopie(skript, heim, roh):
            umgebung = dict(os.environ, HOME=heim, USERPROFILE=heim)
            try:
                p = subprocess.run([sys.executable, '-B', skript, '--merkordner', merk_klon],
                                   input=roh, capture_output=True, timeout=60, env=umgebung)
            except Exception as fehler:
                raise NichtPruefbar('die Kopie des Hooks ließ sich nicht starten: %s' % fehler)
            aus = p.stdout.decode('utf-8', errors='replace')
            try:
                kontext = json.loads(aus)['hookSpecificOutput']['additionalContext']
            except Exception:
                kontext = ''
            notizen = sorted(set(re.findall(r'^  system-notizen/(\S+)$', kontext, re.M)))
            zeilen = kontext.split('\n')
            ortszeilen = [z for z in zeilen if 'claudecode-Klon' in z]
            return p.returncode, notizen, ortszeilen, aus, zeilen[:1], zeilen[-1:]

        ort_soll = ('Die genannten Notizen liegen im claudecode-Klon unter %s/ (dort lesen); '
                    'relative Pfade in Hinweis und Notiz gelten von dessen Wurzel aus.'
                    % klon_notizen.replace('\\', '/'))
        r = lauf_kopie(fremd, heim_mit, eingabe('ausgabe-bekannt', 'k1'))
        fall('5a', 'Kopie in einem Repo ohne system-notizen/, Klon unter ~/source/repo/claudecode: '
                   'genannt, die Kennzeile unverändert, am Ende die Ortszeile mit dem Klonpfad',
             (r[0], r[1], r[2], r[4], r[5]),
             (0, [A], [ort_soll],
              ['SYSTEM-NOTIZ zum Fehlerbild dieses Aufrufs (Hook nenne-system-notiz)'], [ort_soll]))
        r = lauf_kopie(fremd, heim_leer, eingabe('ausgabe-bekannt', 'k2'))
        fall('5b', 'Kopie in einem Repo ohne system-notizen/ und ohne auffindbaren Klon: Exit 0, '
                   'leere Ausgabe', (r[0], r[3]), (0, ''))
        r = lauf_kopie(eigen, heim_mit, eingabe('ausgabe-bekannt', 'k3'))
        fall('5c', 'Kopie in einem Repo mit eigener symptome.json (auch ein Klon wäre da): '
                   'genannt wird die Notiz der eigenen Signaturdatei, ohne Ortszeile',
             (r[0], r[1], r[2]), (0, ['probe-dublette.md'], []))
        # Vorlagenort: die Wurzel liegt vier Ebenen über templates/python, nicht zwei.
        vorlagen_repo = os.path.join(arbeit, 'vorlagen-repo')
        ablegen(os.path.join(vorlagen_repo, 'system-notizen'))
        vorlage_ziel = os.path.join(vorlagen_repo, 'werkzeuge', 'hook-sync', 'templates', 'python')
        os.makedirs(vorlage_ziel, exist_ok=True)
        vorlage = os.path.join(vorlage_ziel, 'nenne-system-notiz.py')
        shutil.copyfile(os.path.abspath(__file__), vorlage)
        p = subprocess.run([sys.executable, '-B', vorlage, '--kontrolle'], capture_output=True,
                           timeout=60, env=dict(os.environ, HOME=heim_mit, USERPROFILE=heim_mit))
        aus = p.stdout.decode('utf-8', errors='replace')
        fall('5d', 'Vorlage unter werkzeuge/hook-sync/templates/python/ eines Repos mit eigener '
                   'symptome.json: --kontrolle prüft die Datei dieses Repos (Pfad in der Ausgabe), '
                   'nicht die des Klons; die Prüfung lief (Exit 1 mit Befund wie 3b)',
             (p.returncode, 'Signaturdatei mit' in aus, 'nicht übersetzbar' in aus,
              os.path.join(vorlagen_repo, 'system-notizen', 'symptome.json') in aus,
              klon_notizen in aus), (1, True, True, True, False))
        hilfe = subprocess.run([sys.executable, '-B', os.path.abspath(__file__), '--help'],
                               capture_output=True, timeout=60)
        fall('3g', 'Hilfeaufruf --help: Exit 0 mit Gebrauchszeile',
             (hilfe.returncode, b'usage' in hilfe.stdout), (0, True))
        fall('3e', 'unbekannter Schalter (der frühere Prüfschalter): Exit 2, nicht still 0',
             lauf(b'', zusatz=['--pr' + 'uefe', '--notizen', fixturnotizen])[0], 2)
        leer_s = lauf(b'', symptome='', zusatz=['--kontrolle', '--notizen', fixturnotizen])
        leer_n = lauf(b'', symptome=notiz_fehlt, zusatz=['--kontrolle', '--notizen', ''])
        fall('3f', '--kontrolle mit leerem --symptome und mit leerem --notizen: je Exit 2 mit der '
                   'Meldung über den leeren Pfad',
             (leer_s[0], 'leerer Pfad' in leer_s[1], leer_n[0], 'leerer Pfad' in leer_n[1]),
             (2, True, 2, True))
    finally:
        shutil.rmtree(arbeit, ignore_errors=True)
    return all(ergebnisse), len(ergebnisse)


# ---------------------------------------------------------------- Einstieg

def main(argumente):
    if not argumente:
        return hook(None, None)
    try:
        import argparse
        parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
        parser.add_argument('--selbstprobe', action='store_true')
        parser.add_argument('--kontrolle', action='store_true')
        parser.add_argument('--symptome', default=None)
        parser.add_argument('--notizen', default=None)
        parser.add_argument('--merkordner', default=None)
        arg = parser.parse_args(argumente)
    except SystemExit as ende:
        # Die Hilfe (-h, --help) endet regulär mit 0.
        if ende.code in (0, None):
            return 0
        # Unbekannter Schalter: Der Hook-Betrieb ruft nie mit Argumenten auf, ein Aufruf mit
        # Argumenten ist eine Prüfung und meldet sein Scheitern mit Exit 2 (Codex-Lauf
        # hinweis-hook-rollout, Befund 1: der frühere Prüfschalter endete sonst still mit 0).
        return 2
    if not (arg.selbstprobe or arg.kontrolle):
        return hook(arg.symptome, arg.merkordner)
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    if arg.kontrolle:
        try:
            symptome, notizen, _ = notizquelle()
            # Nur ein fehlender Schalter nimmt den Standard; ein leerer Pfad endet unten mit Exit 2.
            symptome = symptome if arg.symptome is None else arg.symptome
            notizen = notizen if arg.notizen is None else arg.notizen
            if arg.symptome == '' or arg.notizen == '':
                print('NICHT PRÜFBAR: leerer Pfad bei --symptome oder --notizen. Exit 2.')
                return 2
            if not symptome or not notizen:
                print('NICHT PRÜFBAR: keine Signaturdatei gefunden (eigenes Repo und '
                      'claudecode-Klon). Exit 2.')
                return 2
            return kontrolliere(symptome, notizen)
        except Exception as fehler:
            print('NICHT PRÜFBAR: unerwartete Ausnahme, %s: %s. Exit 2.'
                  % (type(fehler).__name__, fehler))
            return 2
    try:
        print('Selbstprobe:')
        bestanden, zahl = selbstprobe()
    except NichtPruefbar as fehler:
        print('NICHT PRÜFBAR: %s. Exit 2.' % fehler)
        return 2
    except Exception as fehler:
        print('NICHT PRÜFBAR: unerwartete Ausnahme in der Selbstprobe, %s: %s. Exit 2.'
              % (type(fehler).__name__, fehler))
        return 2
    if not bestanden:
        print('Selbstprobe mit Abweichung (%d Fälle). Exit 1.' % zahl)
        return 1
    print('Selbstprobe bestanden (%d Fälle). Exit 0.' % zahl)
    return 0


if __name__ == '__main__':
    _argumente = sys.argv[1:]
    try:
        _code = main(_argumente)
    except BaseException:
        # Im Hook-Betrieb darf nichts nach außen dringen; die Prüfschalter melden Versagen als 2.
        _code = 2 if _argumente else 0
    sys.exit(_code)

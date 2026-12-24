#!/usr/bin/env python3
"""Stop-Hook: eine Bitte an Jürgen um eine Anmeldung geht nur mit Edge-Fenster vorne hinaus.

**Das Problem.** Am 24.12.2026 bat eine LMApp-Sitzung Jürgen zweimal um die Kennwort-Anmeldung
in einem Edge-Fenster, das nicht vorne lag; sie hatte nur `edge-pool.js kennzeichne` aufgerufen.
Die Pflicht, das Fenster vorher nach vorne zu holen und die Lage zu messen, stand schon im Skill
`edge-pool`, wurde aber vergessen (ADR-2026-12-24-063349 im Repo claudecode).

**Was der Hook tut.** Enthält die Schlussantwort (`last_assistant_message`, ohne Code-Fences und
Inline-Code) eine Bitte an Jürgen um eine Anmeldung, lässt er sie nur durch, wenn das Protokoll
`anmeldungen.jsonl` des Edge-Pools (`EDGE_POOL_ROOT`, sonst `~/.edge-pool/`) für die `session_id`
dieser Sitzung in den letzten 15 Minuten eine Zeile mit `vorne: true` trägt. Die Zeile schreibt
`node edge-pool.js anmeldung --port <p>` (Werkzeug im claudecode-Klon unter
`werkzeuge/edge-pool/`), sobald das Fenster nachweislich vorne liegt. Sonst blockiert er einmal
mit dem Hinweis auf diesen Befehl.

Als Bitte zählt ein Teilsatz (getrennt an Satzzeichen, Komma, Doppelpunkt, Zeilenwechsel), der
„melde dich … an“ sagt oder eine Bitte oder Aufforderung an Jürgen ausdrückt und Anmelden,
Anmeldung, Kennwort, Passwort oder Authenticator nennt („melde dich … an“, „bitte anmelden“, „Anmelden klicken“, „Kennwort
eingeben“, „kannst du dich anmelden“). Ein Teilsatz mit Verneinung oder einer Anmeldung, die nur
berichtet wird („Die Anmeldung hat geklappt“, „Du bist jetzt angemeldet“), zählt nicht.

Eigenschaften wie bei `check-turn-ende.py`: blockiert höchstens einmal je Turn
(`stop_hook_active` lässt immer durch); fail-open (jeder Fehler, keine Eingabe, keine
`session_id` -> Exit 0); Ventil `KEIN_ANMELDE_RIEGEL=1`. Blockiert wird mit JSON
`{"decision": "block", "reason": ...}` auf stdout und derselben Begründung auf stderr, Exit 2.

Selbstprobe: `python check-anmeldebitte.py --selbstprobe` ruft den Hook je Fall als eigenen
Prozess über stdin auf (Temp-Pool-Wurzel per `EDGE_POOL_ROOT`); Exit 0 bestanden, 1 Befund in
einem Fall, 2 null Treffer über alle Positivfälle (Riegel wirkungslos).
"""
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile

FRIST_MINUTEN = 15
PROTOKOLLNAME = 'anmeldungen.jsonl'

LOGIN = re.compile(r'\b(an(?:zu)?melden|anmeldung\w*|anmeldefenster\w*|anmeldeseite\w*|einloggen|kennwort\w*|passwort\w*|authenticator\w*)\b')
MUSTER = [
    re.compile(r'\bmelde?\s+dich\b.*\ban\b'),
    re.compile(r'\b(?:dich|du)\b.*\b(?:an(?:zu)?melden|einloggen)\b'),
    re.compile(r'\b(?:gib|tipp|tippe|trag|trage|klick|klicke|bestätige|drück|drücke|wähle)\b'),
    re.compile(r'\b(?:anmelden|kennwort|passwort)\s+(?:klicken|eingeben|eintippen|eintragen|bestätigen)\b'),
    re.compile(r'\b(?:kannst|könntest|magst|würdest|willst)\s+du\b'),
    re.compile(r'\bbitte\b'),
]
VERNEINT = re.compile(r'\b(?:nie|niemals|nicht|nichts|nirgends|nirgendwo|kein|keine|keinen)\b')
# Kennwort ändern oder zurücksetzen ist keine Anmeldung in einem Fenster (gemessen 24.12.2026 an 9592 Antworttexten).
AENDERN = re.compile(r'\b(?:änder\w*|geändert|zurücksetz\w*|zurückgesetzt)\b')
# „Bitte“ als Hauptwort („eine Bitte um Anmeldung“) ist keine Bitte an Jürgen.
BITTE_NOMEN = re.compile(r'\b(?:eine|einer|jede|jeder|die|der|deine|meine|seine|ihre|keine|diese|dieser)\s+bitte\b')
BERICHT = re.compile(r'\b(?:bevor|nachdem|hast|hattest|hatte|wolltest|musstest|konntest|bist|warst|wurde|wurden|ist|war|hat|habe|geklappt|erfolgreich)\b')
# Backtick- und Tilden-Fences, Zaun nur am Zeilenanfang (Codex-Befund Lauf 1, Rückfrage Runde 1).
FENCE = re.compile(r'^[ \t]*(`{3,}|~{3,}).*?(?:^[ \t]*\1[ \t]*$|\Z)', re.M | re.S)
URL = re.compile(r'\b(?:https?|ftp)://\S*[^\s.,;:!?)\]“”"\']', re.I)  # Satzzeichen am Ende bleibt stehen  # vor dem Zerlegen entfernt, sonst trennt der Doppelpunkt die Bitte
INLINE = re.compile(r'`[^`\n]*`')
TEILSATZ = re.compile(r'[.!?;]+(?=\s|$)|[,:\n]+')  # Punkt nur vor Leerraum: Adressen wie a.b@c.de bleiben ganz
PORT = re.compile(r'\bport\s+(\d{4,5})\b', re.I)


def bitte_teilsatz(text):
    """Der erste Teilsatz, der eine Bitte um Anmeldung ist, sonst None."""
    rein = URL.sub(' URL ', INLINE.sub(' ', FENCE.sub(' ', text or '')))
    for teil in TEILSATZ.split(rein):
        t = teil.strip().lower()
        # Eine Verneinung hebt nur einen Teilsatz ohne „bitte“ auf: „Gib bitte das nicht gespeicherte Kennwort ein“
        # bleibt eine Bitte (Codex-Befund Lauf 1), „Du musst also nichts mehr anmelden“ nicht.
        if not t or AENDERN.search(t) or (VERNEINT.search(t) and not re.search(r'\bbitte\b', BITTE_NOMEN.sub(' ', t))):
            continue
        if MUSTER[0].search(t):
            return teil.strip()
        if not LOGIN.search(t):
            continue
        if MUSTER[3].search(t):
            return teil.strip()
        if BERICHT.search(t):
            continue
        ohne_nomen = BITTE_NOMEN.sub(' ', t)
        ich = re.search(r'\bich\b', t)  # „ich bestätige“ ist kein Imperativ
        if (MUSTER[1].search(t) or (MUSTER[2].search(t) and not ich) or MUSTER[4].search(t)
                or MUSTER[5].search(ohne_nomen)):
            return teil.strip()
    return None


def protokoll_pfad():
    wurzel = os.environ.get('EDGE_POOL_ROOT') or os.path.join(os.path.expanduser('~'), '.edge-pool')
    return os.path.join(wurzel, PROTOKOLLNAME)


def frisch_vorne(sitzung, jetzt=None):
    """True, wenn das Protokoll für diese Sitzung eine Zeile mit vorne=true aus den letzten 15 Minuten trägt."""
    jetzt = jetzt or datetime.datetime.now(datetime.timezone.utc)
    try:
        with open(protokoll_pfad(), encoding='utf-8') as f:
            zeilen = f.readlines()[-2000:]
    except OSError:
        return False
    for z in reversed(zeilen):
        try:
            e = json.loads(z)
            if not isinstance(e, dict) or e.get('sitzung') != sitzung or e.get('vorne') is not True:
                continue
            zeit = datetime.datetime.fromisoformat(str(e.get('zeit', '')).replace('Z', '+00:00'))
            if zeit.tzinfo is None:
                zeit = zeit.replace(tzinfo=datetime.timezone.utc)
            alter = (jetzt - zeit).total_seconds()
            if -60 <= alter <= FRIST_MINUTEN * 60:
                return True
        except Exception:
            continue
    return False


def entscheide(daten):
    """(blocken, grund)."""
    if not isinstance(daten, dict) or daten.get('stop_hook_active'):
        return False, ''
    sitzung = daten.get('session_id')
    if not sitzung:
        return False, ''
    nachricht = daten.get('last_assistant_message') or ''
    teil = bitte_teilsatz(nachricht)
    if not teil:
        return False, ''
    if frisch_vorne(sitzung):
        return False, ''
    m = PORT.search(nachricht)
    port = m.group(1) if m else '<p>'
    grund = (
        'Anmeldebitte ohne Edge-Fenster vorne (ADR-2026-12-24-063349): Deine Antwort bittet Jürgen um '
        'eine Anmeldung („%s“), aber für diese Sitzung steht in den letzten %d Minuten keine Messung '
        'mit Fenster vorne. Ruf zuerst `node werkzeuge/edge-pool/edge-pool.js anmeldung --port %s` auf '
        '(Werkzeug im claudecode-Klon; bei mehreren Anmeldetabs mit --tab <targetId>). Er holt den '
        'Anmeldetab nach vorne, misst Rechner und Monitor und gibt eine fertige Meldung als erste '
        'Zeile aus; nur mit Exit 0 liegt das Fenster vorne. Übernimm Rechner, Monitor und Titel aus '
        'dieser Zeile in die Bitte und schreib die Antwort dann neu. Kennwort und zweiten Faktor gibt '
        'nur Jürgen ein. Betrifft die Bitte kein Edge-Fenster (etwa eine Anwendung auf dem Rechner), '
        'sag das in einem Satz; der Hook hält höchstens einmal je Turn an.' % (teil[:120], FRIST_MINUTEN, port)
    )
    return True, grund


def main():
    for strom in (sys.stdout, sys.stderr):
        try:
            strom.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass
    try:
        if os.environ.get('KEIN_ANMELDE_RIEGEL'):
            return 0
        roh = sys.stdin.buffer.read()
        if not roh:
            return 0
        daten = json.loads(roh.decode('utf-8', 'replace'))
        blocken, grund = entscheide(daten)
        if not blocken:
            return 0
        print(json.dumps({'decision': 'block', 'reason': grund}, ensure_ascii=False))
        print(grund, file=sys.stderr)
        return 2
    except Exception:
        return 0


def selbstprobe():
    # Sollwerte stehen hier fest (ADR-2026-12-24-063349, Fertig wenn 3), nicht aus den Konstanten des Hooks.
    sitzung = 'probe-sitzung-anmeldebitte'
    positiv = [
        'Bitte melde dich im Edge-Fenster an.',
        'Klick dort bitte auf Anmelden.',
        'Kannst du dich im Fenster anmelden?',
        'Gib bitte dein Kennwort ein.',
        'Das Fenster liegt auf DISPLAY1. Bitte im Fenster „LM: bitte Anmelden klicken“ Anmelden klicken.',
        'Ich brauche dich kurz: melde dich bitte in Port 9440 mit Juergen.Beck@lm-ag.de an, dann lese ich weiter.',
        'Bestätige die Anforderung bitte in der Authenticator-App.',
        'Make.powerapps.com wartet auf die Anmeldung.\n\nKannst du dort das Kennwort eingeben?',
        'Melde dich bitte unter https://make.powerapps.com/environments an.',
        'Das ist der Link https://example.org. Kannst du dich anmelden?',
        'Gib bitte das nicht gespeicherte Kennwort ein.',
    ]
    grauzone = [
        'Die Anmeldung im Profil lm hat geklappt.',
        'Das Kennwortfeld war leer, der Browser trug nichts ein.',
        'Du bist jetzt angemeldet.',
        'Ich habe den Text so vorbereitet:\n\n```\nBitte melde dich im Edge-Fenster an.\n```\n\nEr ist noch nicht gesendet.',
        'Der Befehl `edge-pool.js anmelden --profil lm` lief ohne Befund.',
        'Sitzungen klicken nie selbst auf Anmelden, Kennwort und zweiter Faktor bleiben bei dir.',
        'Die Anmeldehilfe hat das Konto gewählt, Teams ist offen.',
        'Bitte prüfe die Liste im Anhang.',
        'Gestern war die Anmeldung nötig, heute nicht mehr.',
        'Gestern wolltest du dich im Profil hso anmelden, das Fenster hatte sich aber geschlossen.',
        'Du musst also nichts mehr anmelden.',
        'Bevor ich dich um eine Anmeldung bitte, hole ich das Fenster nach vorne.',
        'Der Hook hält jede Bitte um Anmeldung an.',
        'Danach bestätige ich das gespeicherte Kennwort im Werkzeug.',
        'Bei Nein ändere bitte sofort dein Amazon-Passwort.',
        'Der Entwurf lautet:\n\n~~~\nBitte melde dich im Edge-Fenster an.\n~~~\n\nEr ist nicht gesendet.',
        'Zitat:\n\n~~~~\nZeile mit ~~~ im Text\nBitte melde dich im Edge-Fenster an.\n~~~~\n\nNur zitiert.',
    ]
    bitte = positiv[0]
    jetzt = datetime.datetime.now(datetime.timezone.utc)

    def zeile(s, minuten, vorne=True):
        return json.dumps({'zeit': (jetzt - datetime.timedelta(minutes=minuten)).isoformat(), 'sitzung': s,
                           'port': 9440, 'pool': 'lmapp', 'rechner': 'PROBE', 'vorne': vorne})

    prot_proben = [  # (name, protokollzeilen, eingabe, soll_blocken)
        ('frische Zeile dieser Sitzung', [zeile(sitzung, 2)], {'last_assistant_message': bitte, 'session_id': sitzung}, False),
        ('Zeile vor 20 Minuten', [zeile(sitzung, 20)], {'last_assistant_message': bitte, 'session_id': sitzung}, True),
        ('Zeile fremder Sitzung', [zeile('andere-sitzung', 2)], {'last_assistant_message': bitte, 'session_id': sitzung}, True),
        ('Zeile mit vorne false', [zeile(sitzung, 2, vorne=False)], {'last_assistant_message': bitte, 'session_id': sitzung}, True),
        ('stop_hook_active', [], {'last_assistant_message': bitte, 'session_id': sitzung, 'stop_hook_active': True}, False),
        ('fehlende session_id', [], {'last_assistant_message': bitte}, False),
        ('kaputte Protokollzeile', ['{kaputt', zeile(sitzung, 3)], {'last_assistant_message': bitte, 'session_id': sitzung}, False),
    ]
    befunde, treffer = [], 0

    def lauf(eingabe, protokoll):
        with tempfile.TemporaryDirectory() as d:
            if protokoll is not None:
                with open(os.path.join(d, 'anmeldungen.jsonl'), 'w', encoding='utf-8') as f:
                    f.write('\n'.join(protokoll) + '\n')
            env = dict(os.environ, EDGE_POOL_ROOT=d)
            env.pop('KEIN_ANMELDE_RIEGEL', None)
            r = subprocess.run([sys.executable, '-B', os.path.abspath(__file__)], input=eingabe.encode('utf-8'),
                               capture_output=True, env=env, timeout=30)
            return r.returncode, r.stdout.decode('utf-8', 'replace')

    def blockt(code, aus):
        try:
            obj = json.loads(aus)
            return code == 2 and obj.get('decision') == 'block' and 'edge-pool.js anmeldung --port' in obj.get('reason', '')
        except Exception:
            return False

    for text in positiv:
        code, aus = lauf(json.dumps({'last_assistant_message': text, 'session_id': sitzung}), None)
        if blockt(code, aus):
            treffer += 1
        else:
            befunde.append('Bitte nicht blockiert: %r -> Exit %s' % (text[:70], code))
    for text in grauzone:
        code, aus = lauf(json.dumps({'last_assistant_message': text, 'session_id': sitzung}), None)
        if code != 0 or aus.strip():
            befunde.append('Grauzone fälschlich blockiert: %r -> Exit %s' % (text[:70], code))
    for name, prot, eingabe, soll in prot_proben:
        code, aus = lauf(json.dumps(eingabe), prot)
        ist = blockt(code, aus)
        if ist != soll or (not soll and (code != 0 or aus.strip())):
            befunde.append('Protokollfall %s: erwartet %s, Exit %s' % (name, 'block' if soll else 'durch', code))
    for name, roh in (('kaputtes JSON', '{kaputt'), ('leere Eingabe', '')):
        code, aus = lauf(roh, None)
        if code != 0 or aus.strip():
            befunde.append('%s: Exit %s, Ausgabe %r' % (name, code, aus[:60]))
    # Port-Hinweis: steht ein Port in der Antwort, nennt ihn der Grund.
    code, aus = lauf(json.dumps({'last_assistant_message': positiv[5], 'session_id': sitzung}), None)
    if '--port 9440' not in aus:
        befunde.append('Port aus der Antwort nicht in den Hinweis übernommen')
    gesamt = len(positiv) + len(grauzone) + len(prot_proben) + 3
    for b in befunde:
        print('BEFUND: ' + b)
    if treffer == 0:
        print('Selbstprobe: null Treffer über %d Positivfälle, Riegel wirkungslos.' % len(positiv))
        return 2
    if befunde:
        print('Selbstprobe: %d von %d Fällen mit Befund.' % (len(befunde), gesamt))
        return 1
    print('Selbstprobe bestanden: %d Fälle (%d Bitten blockiert, %d Grauzone durchgelassen, %d Protokollfälle, '
          '3 Rand- und Hinweisfälle).' % (gesamt, len(positiv), len(grauzone), len(prot_proben)))
    return 0


if __name__ == '__main__':
    if sys.argv[1:] == ['--selbstprobe']:
        # Außerhalb des fail-open-Zweigs: Eine scheiternde Selbstprobe endet mit Exit 2, nie mit 0 (Codex-Befund Lauf 1).
        try:
            for strom in (sys.stdout, sys.stderr):
                try:
                    strom.reconfigure(encoding='utf-8', errors='replace')
                except Exception:
                    pass
            sys.exit(selbstprobe())
        except SystemExit:
            raise
        except BaseException as e:
            print('Selbstprobe konnte nicht laufen: %r' % (e,))
            sys.exit(2)
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)

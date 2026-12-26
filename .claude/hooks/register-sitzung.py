#!/usr/bin/env python3
"""SessionStart und UserPromptSubmit: eigenen Registereintrag anlegen beziehungsweise auffrischen.

Das Register liegt zentral unter `~/.claude/sessions-aktiv/`, damit auch repo-übergreifende
Kollisionen sichtbar werden (ADR-2026-08-29-1805). Der Eintrag stirbt nicht durch Zeitablauf,
sondern erst, wenn sein Prozess weg ist (ADR-2026-08-29-1812); dieser Hook hält deshalb nur das
Lebenszeichen frisch und meldet nichts.

Bei SessionStart nennt er die eigene Adresse einmal, damit die Sitzung weiß, unter welchem Namen
sie erreichbar ist und wie sie andere adressiert.

In der Desktop-App trägt er die Anschreibadresse selbst ein (ADR-2026-12-26-105840 im Repo
claudecode): Die App gibt ihre Kennung `local_...` in CLAUDE_CODE_HOST_SESSION_ID mit, und SendMessage
nimmt genau diese an. Eine Sitzung, die aus einer anderen heraus im Terminal startet, kann die
Variable erben; dann nennt die App-Datei der Kennung die andere, und sie gilt nicht. Bei einer neuen
Sitzung nennt die App-Datei beim Start noch keine Sitzung oder fehlt noch ganz (26.12.2026: 35 und 1
von 36 neuen Sitzungen); dann trägt der Start die Kennung vorläufig ein, denn viele Sitzungen bekommen
nur eine Eingabe. Die Eingaben prüfen nach: Nennt die Datei eine andere Sitzung oder fehlt sie auch bei
der zweiten Eingabe, fällt die Kennung weg, und der Pflichtschritt kommt dort. In allen anderen Fällen meldet die Sitzung ihren Namen wie bisher selbst. Ein gemeldeter Name bleibt, eine `local_...`-Adresse wird bei
jedem Start neu bestätigt und fällt sonst weg. Nennt das Ereignis eine andere Sitzung als die
Umgebung, ist die Umgebung geerbt: Name und Adresse im Eintrag gehören dann der Elternsitzung und
bleiben unberührt.

Fail-open: jeder Fehler -> Exit 0.
"""
import glob
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass


PASSEND, STARTEND, FEHLT, UNBEKANNT = 'passend', 'startend', 'fehlt', 'unbekannt'


def app_ordner():
    """Mögliche Datenordner der Desktop-App (Windows, Windows alt, macOS)."""
    lokal, roaming = os.environ.get('LOCALAPPDATA'), os.environ.get('APPDATA')
    ordner = sorted(glob.glob(os.path.join(glob.escape(lokal), 'Claude-Data', 'claude_*'))) if lokal else []
    if roaming:
        ordner.append(os.path.join(roaming, 'Claude'))
    ordner.append(os.path.join(os.path.expanduser('~'), 'Library', 'Application Support', 'Claude'))
    return ordner


def app_kennung(session_id):
    """(Kennung `local_...`, Befund): Führt die Desktop-App genau diese Sitzung unter ihrer Kennung?"""
    kennung = os.environ.get('CLAUDE_CODE_HOST_SESSION_ID') or ''
    if not session_id or not re.fullmatch(r'local_[\w-]+', kennung):
        return '', UNBEKANNT
    konto = os.environ.get('CLAUDE_CODE_ACCOUNT_UUID')
    firma = os.environ.get('CLAUDE_CODE_ORGANIZATION_UUID')
    teile = [glob.escape(konto), glob.escape(firma)] if konto and firma else ['*', '*']
    ablagen = [os.path.join(glob.escape(ordner), 'claude-code-sessions') for ordner in app_ordner()]
    if (any(glob.glob(os.path.join(a, *teile)) for a in ablagen)
            and not any(glob.glob(os.path.join(a, '*', '*', kennung + '.json')) for a in ablagen)):
        return kennung, FEHLT
    befund = UNBEKANNT
    for ablage in ablagen:
        for datei in glob.glob(os.path.join(ablage, *teile, kennung + '.json')):
            try:
                with open(datei, encoding='utf-8') as fh:
                    genannt = json.load(fh).get('cliSessionId')
            except Exception:
                genannt = None    # wird gerade geschrieben
            if genannt == session_id:
                return kennung, PASSEND
            if not genannt:
                befund = STARTEND
    return kennung, befund


def umgebung_geerbt(reg, ereignis_id):
    """Nennt das Ereignis eine andere Sitzung als die Umgebung, stammt diese von der Elternsitzung."""
    return bool(ereignis_id) and ereignis_id != reg.eigene_session_id()


def trage_app_kennung_ein(reg, ich, beim_start=False):
    """Trägt die App-Kennung als Anschreibadresse ein, wo keine gemeldet ist. Liefert den Befund."""
    name = ich.get('anschreibname') or ''
    if name and not name.startswith('local_'):
        return PASSEND
    kennung, befund = app_kennung(reg.eigene_session_id())
    if (befund == PASSEND or beim_start and befund in (STARTEND, FEHLT)) and name != kennung and reg.melde_anschreibname(kennung):
        ich['anschreibname'] = kennung
    return befund


def vergiss_app_kennung(reg, ich):
    """Nimmt eine früher eingetragene App-Adresse heraus, die die App nicht mehr bestätigt."""
    ich.pop('anschreibname', None)
    datei = reg.register_verzeichnis() / ('%s.json' % ich['kennung'])
    eintrag = json.loads(datei.read_text(encoding='utf-8'))
    eintrag.pop('anschreibname', None)
    reg.schreibe(eintrag)


def merker(ich):
    """Datei, die festhält, dass die App die Kennung beim Start noch nicht bestätigt hat."""
    return os.path.join(tempfile.gettempdir(), 'claude-register-startend-%s' % ich['kennung'])


def pflichtschritt(reg):
    return [
        'PFLICHTSCHRITT, einmal je Sitzung: Die Adresse oben ist NICHT der Name, unter dem '
        'SendMessage dich erreicht, und der Sitzungstitel auch nicht (ADR-2026-08-29-211414).',
        'Ruf einmal ListAgents auf - die erste Zeile nennt deinen Namen - und trage ihn ein.',
        'Der Name allein genügt nicht, wenn ihn eine zweite Sitzung auch trägt: leg die '
        'vollständige Ausgabe in eine Datei und übergib sie, dann trägt das Werkzeug die '
        'unterscheidende Referenz selbst nach (ADR-2026-09-01-195703).',
        '    %s "<name>" --peers <datei>' % reg.werkzeug_aufruf('melde-namen.py'),
        'Ohne das kann dich keine andere Sitzung anschreiben.',
    ]


def melde(ereignis, zeilen):
    print(json.dumps({'hookSpecificOutput': {
        'hookEventName': ereignis,
        'additionalContext': '\n'.join(zeilen)}}, ensure_ascii=False))


def bei_eingabe(reg, ich):
    befund = trage_app_kennung_ein(reg, ich)
    if befund == STARTEND or not os.path.exists(merker(ich)):
        return
    if befund == FEHLT and not os.path.getsize(merker(ich)):
        with open(merker(ich), 'w') as fh:    # Die App kann noch dabei sein; bei der zweiten Eingabe nicht mehr.
            fh.write('1')
        return
    os.remove(merker(ich))
    if befund != PASSEND:
        if ich.get('anschreibname'):
            vergiss_app_kennung(reg, ich)
        melde('UserPromptSubmit', ['SITZUNGSREGISTER (Hook register-sitzung)', '',
                                   'Deine Adresse im Register: %s' % ich.get('adresse'), ''] + pflichtschritt(reg))


def main():
    try:
        roh = sys.stdin.read()
    except Exception:
        roh = ''
    try:
        daten = json.loads(roh) if roh else {}
    except Exception:
        daten = {}
    ereignis = daten.get('hook_event_name') or ''

    import sitzungsregister_lib as reg
    geerbt = umgebung_geerbt(reg, daten.get('session_id'))
    pfad = reg.herzschlag()
    if pfad is None:
        return 0
    if ereignis != 'SessionStart':
        with open(pfad, encoding='utf-8') as fh:
            ich = json.load(fh)
        # Erst nach dem Schließen: Windows ersetzt keine geöffnete Datei.
        if not geerbt:
            bei_eingabe(reg, ich)
        return 0

    eintrag = reg.lies_register(entferne_verwaiste=False)
    eigene = [e for e in eintrag if e.get('kennung') == reg.kennung_aus(reg.eigene_session_id())]
    if not eigene:
        return 0
    ich = eigene[0]
    if geerbt:
        befund = UNBEKANNT
        ich = {k: v for k, v in ich.items() if k != 'anschreibname'}
    else:
        befund = trage_app_kennung_ein(reg, ich, beim_start=True)
        if befund == UNBEKANNT and ich.get('anschreibname'):
            vergiss_app_kennung(reg, ich)
    if befund in (STARTEND, FEHLT):
        with open(merker(ich), 'w'):
            pass
    fremde = [e for e in eintrag if e.get('kennung') != ich.get('kennung')]

    zeilen = [
        'SITZUNGSREGISTER (Hook register-sitzung)',
        '',
        'Deine Adresse im Register: %s' % ich.get('adresse'),
    ]
    if ich.get('anschreibname'):
        zeilen.append('Dein Anschreibname: %s (so erreicht dich SendMessage)'
                      % (reg.anschreib_adresse(ich) or ich.get('anschreibname')))
        hinweis = reg.unterscheidungs_hinweis(ich, eintrag)
        if hinweis:
            zeilen.append(hinweis)
    else:
        zeilen += [''] + pflichtschritt(reg)
    if fremde:
        zeilen.append('')
        zeilen.append('Weitere eingetragene Sitzungen (%d):' % len(fremde))
        for e in sorted(fremde, key=lambda x: x.get('alter_sekunden') or 0)[:8]:
            zeilen.append('  %s | %s, Lebenszeichen %s%s' % (
                e.get('adresse'), e.get('zustand'), reg.alter_text(e.get('alter_sekunden')),
                ' | SendMessage: %s' % (reg.anschreib_adresse(e) or e['anschreibname'])
                if e.get('anschreibname') else ''))
        zeilen.append('')
        zeilen.append('Ruhend heißt erreichbar, nicht tot. Bei Überschneidung zuerst dort '
                      'nachfragen, statt die Arbeit doppelt zu machen.')
    zeilen.append('')
    zeilen.append('Sobald der Strang feststeht: Titel setzen als '
                  '"<repo>/<strang> · <rolle> · <kennung>" (Rolle aus bau, abnahme, beobachtung). '
                  'Der Titel beschriftet die Sitzung für Jürgen, er ist nicht die Adresse.')

    melde('SessionStart', zeilen)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)

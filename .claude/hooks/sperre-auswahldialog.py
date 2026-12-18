#!/usr/bin/env python3
"""PreToolUse (AskUserQuestion): lehnt jeden Auswahldialog ab, Fragen an Jürgen kommen als Text.

**Das Problem.** Eine Sitzung, die einen Auswahldialog öffnet, beendet ihren Turn nicht: Sie
wartet im Werkzeugaufruf, bis Jürgen in der App klickt. Solange bleibt jede Nachricht an sie
eingereiht, eine Antwort über den Sprachzugang oder WhatsApp kommt nicht an, und der Stop-Hook
`check-turn-ende.py` trägt die Frage nicht in die Sammelstelle offener Fragen ein (gemessen am
15.12.2026: zwei Nachrichten warteten 35 Minuten, bis der Dialog in der App beantwortet war).
Jürgen hat deshalb am 15.12.2026 entschieden, dass Sitzungen den Dialog gar nicht mehr benutzen
(ADR-2026-12-15-125534 im Repo claudecode).

**Was der Hook tut.** Trägt die Eingabe `tool_name == "AskUserQuestion"`, gibt er genau ein
JSON-Objekt mit `permissionDecision: "deny"` aus; der Grund sagt der Sitzung, wie sie stattdessen
fragt. Er sperrt ohne Ausnahme, gleich wie `tool_input` aussieht.

Fail-open: keine Eingabe, kaputtes JSON, kein Objekt, anderes oder fehlendes Werkzeug, jeder
Fehler -> Exit 0 ohne Ausgabe.

Selbstprobe: `python sperre-auswahldialog.py --selbstprobe` ruft den Hook je Fall als eigenen
Prozess über stdin auf; Exit 0 bestanden, 1 Befund in einem Fall, 2 null Treffer über alle
Positivfälle (Sperre wirkungslos).
"""
import json
import subprocess
import sys

WERKZEUG = 'AskUserQuestion'
PFLICHTSATZ = 'Stell die Frage als normalen Text in den letzten Absatz'
GRUND = (
    'Auswahldialog gesperrt (ADR-2026-12-15-125534): Ein offener Dialog hält diese Sitzung fest, '
    'Nachrichten aus dem Sprachzugang kommen dann nicht an, und die Sammelstelle offener Fragen '
    'sieht die Frage nicht. ' + PFLICHTSATZ + ': Frage, nummerierte Antwortmöglichkeiten und deine '
    'Empfehlung ohne Leerzeile in einem Absatz, weil die Sammelstelle nur den letzten Absatz '
    'speichert. Beende danach den Turn; die Frage wird dann eingetragen, und die Antwort kommt im '
    'Chat oder als Nachricht. Versuche den Dialog nicht erneut.'
)


def entscheide(daten):
    """Das deny-Objekt für einen Auswahldialog, sonst None."""
    if not isinstance(daten, dict) or daten.get('tool_name') != WERKZEUG:
        return None
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                   'permissionDecision': 'deny',
                                   'permissionDecisionReason': GRUND}}


def main():
    try:
        roh = sys.stdin.read()
        if not roh:
            return 0
        daten = json.loads(roh)
    except Exception:
        return 0
    aus = entscheide(daten)
    if aus is not None:
        sys.stdout.write(json.dumps(aus, ensure_ascii=True))
    return 0


def selbstprobe():
    # Name und Pflichtsatz stehen hier als feste Werte aus dem ADR, nicht aus den Konstanten des Hooks: Eine Probe,
    # die ihren Sollwert aus dem geprüften Werkzeug holt, bestünde auch mit falschem Namen (Abnahme Runde 1).
    name = 'AskUserQuestion'
    satz = 'Stell die Frage als normalen Text in den letzten Absatz'
    sperren = [
        {'tool_name': name, 'tool_input': {'questions': [{'question': 'A oder B?',
                                                               'options': [{'label': 'A'}]}]}},
        {'tool_name': name, 'tool_input': {}},
        {'tool_name': name},
        {'tool_name': name, 'tool_input': None, 'permission_mode': 'plan'},
        {'tool_name': name, 'tool_input': {}, 'agent_id': 'a1'},
    ]
    durchlassen = [
        json.dumps({'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}),
        json.dumps({'tool_name': 'TaskCreate', 'tool_input': {}}),
        json.dumps({'tool_name': 'ExitPlanMode', 'tool_input': {}}),
        json.dumps({'tool_name': 'askuserquestion'}),
        json.dumps({'tool_input': {}}),
        json.dumps(None),
        json.dumps([{'tool_name': name}]),
        '{kaputt',
        '',
    ]
    befunde, treffer = [], 0

    def lauf(eingabe):
        r = subprocess.run([sys.executable, '-B', __file__], input=eingabe, capture_output=True,
                           text=True, encoding='utf-8', timeout=30)
        return r.returncode, r.stdout

    for fall in sperren:
        code, aus = lauf(json.dumps(fall))
        try:
            obj = json.loads(aus)
            h = obj['hookSpecificOutput']
            ok = (code == 0 and set(obj) == {'hookSpecificOutput'}
                  and h.get('hookEventName') == 'PreToolUse'
                  and h.get('permissionDecision') == 'deny'
                  and satz in h.get('permissionDecisionReason', ''))
        except Exception:
            ok = False
        if ok:
            treffer += 1
        else:
            befunde.append('nicht gesperrt: %r -> Exit %s, Ausgabe %r' % (fall, code, aus[:80]))
    for eingabe in durchlassen:
        code, aus = lauf(eingabe)
        if code != 0 or aus.strip():
            befunde.append('fälschlich gesperrt oder Fehler: %r -> Exit %s, Ausgabe %r'
                           % (eingabe, code, aus[:80]))
    gesamt = len(sperren) + len(durchlassen)
    for b in befunde:
        print('BEFUND: ' + b)
    if treffer == 0:
        print('Selbstprobe: null Treffer über %d Sperrfälle, Sperre wirkungslos.' % len(sperren))
        return 2
    if befunde:
        print('Selbstprobe: %d von %d Fällen mit Befund.' % (len(befunde), gesamt))
        return 1
    print('Selbstprobe bestanden: %d Fälle (%d gesperrt, %d durchgelassen).'
          % (gesamt, len(sperren), len(durchlassen)))
    return 0


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    if sys.argv[1:] == ['--selbstprobe']:
        sys.exit(selbstprobe())
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)

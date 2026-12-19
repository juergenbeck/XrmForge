#!/usr/bin/env python3
"""Stop-Hook: gibt die eigenen Ansprüche auf saubere Dateien am Turn-Ende zurück.

Warum es das gibt
-----------------
Ein Anspruch im Sitzungsregister schützt davor, dass ein fremder Commit die eigene
uncommittete Arbeit mitnimmt (ADR-2026-08-29-192830). Sobald die Datei committet ist,
schützt er nichts mehr, blockiert aber weiter jeden fremden Commit, bis die Sitzung ihn
freigibt oder ihr Prozess endet. Die Freigabe aus ADR-2026-08-30-222543 hatte bis hierhin
keinen Auslöser im Ablauf, und gemessen am Riegel-Protokoll gingen 30 von 69 Blockaden auf
Halter zurück, die länger als eine Stunde still waren, 27 davon über vier Stunden
(ADR-2026-09-12-110133).

Was er tut
----------
Für jeden eigenen Anspruch prüft er im Repo des Eintrags, ob die Datei im Index steht (`git
ls-files --error-unmatch`) und `git status --porcelain --untracked-files=all -- <pfad>` leer
bleibt. Dann ist sie getrackt und gegenüber HEAD unverändert, es gibt nichts zu schützen, und
der Anspruch wird über `gib_anspruch_frei` zurückgenommen. Sonst bleibt er stehen, also bei
einer uncommitteten Änderung (` M`), einer Löschung (` D`), einer untrackten Datei (`??`) und
ausdrücklich auch bei einer ignorierten oder per Konfiguration ausgeblendeten untrackten Datei,
über die `git status` schweigt (ADR-2026-12-19-092508, Nachtrag 1). Deckt ein Platzhalter den
Pfad mit, bleiben beide stehen, weil `gib_anspruch_frei` den Platzhalter mitnähme.

Warum nicht `git diff HEAD --quiet`: Das meldet für eine **untrackte** Datei ebenfalls „keine
Abweichung" (gemessen 12.09.2026: Rückgabewert 0 auf einer nie committeten Datei). Der Hook hätte
damit genau der Arbeit den Schutz genommen, für die der Riegel da ist, denn eine frisch angelegte
Datei kann eine fremde Sitzung mitstagen. Gefunden in der Abnahme zu ADR-2026-09-12-110133.

Ein absoluter Anspruch entsteht, wenn der Pfad außerhalb des Repos des Eintrags liegt. Liegt er
in einem anderen git-Repo, gilt dieselbe Messung dort, relativ zu dessen Wurzel. Liegt er in
keinem git-Arbeitsbaum (Memory unter `~/.claude/projects/<id>/memory/`, Scratchpad, Temp), kann
ihn kein Commit enthalten, der Riegel nie an ihm blocken; er hält dann nur noch den Melder wach,
und der Hook gibt ihn frei (ADR-2026-12-19-092508). Im Zweifel, etwa ohne existierenden
Vorfahren oder bei einem anderen git-Fehler, bleibt er stehen.

Was er NICHT tut
----------------
Er fasst keinen fremden Eintrag an (`gib_anspruch_frei` lehnt das ohnehin ab), er meldet
nichts und er blockt nie: Jeder Fehler endet still mit Code 0, damit ein kaputter Hook keine
Eingabe abweist (ADR-2026-09-02-141242).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _git(args, cwd):
    """git ohne geerbte GIT_*-Umgebung: Ein gesetztes GIT_DIR oder GIT_INDEX_FILE des Aufrufers
    würde sonst ein anderes Repo messen als das, in dem der Pfad liegt."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    return subprocess.run(['git'] + list(args), cwd=cwd, env=env, capture_output=True,
                          text=True, encoding='utf-8', errors='replace', timeout=20)


def _pfadmuster(pfad: str) -> str:
    """Pfadangabe für git. Unter Windows führt das Register Ansprüche kleingeschrieben
    (`normpfad`), git vergleicht Pfadangaben aber mit Groß- und Kleinschreibung: `git status --
    agents.md` findet eine geänderte `AGENTS.md` nicht und meldet sie damit als sauber (gemessen
    19.12.2026, Codex-Rückfrage zu ADR-2026-12-19-092508). Deshalb unter Windows `icase`;
    `literal`, damit Zeichen wie `[` im Dateinamen nicht als Muster gelten."""
    return ':(icase,literal)' + pfad if os.name == 'nt' else ':(literal)' + pfad


def ist_sauber(repo: str, pfad: str) -> bool:
    """True, wenn die Datei getrackt und gegenüber HEAD unverändert ist.

    Zwei Messungen, beide müssen bestehen: `git ls-files --error-unmatch -- <pfad>` belegt, dass
    der Pfad im Index steht, also getrackt ist; eine untrackte, auch eine per .gitignore
    ignorierte oder per `status.showUntrackedFiles=no` ausgeblendete Datei fällt hier heraus
    (Codex-Befund zu ADR-2026-12-19-092508). Danach `git status --porcelain
    --untracked-files=all -- <pfad>`: eine leere Ausgabe heißt unverändert, jede Zeile heißt
    schützenswert, auch eine Löschung. Allein die leere Statusausgabe genügte nicht: `git diff
    HEAD --quiet` meldet eine untrackte Datei als sauber (ADR-2026-09-12-110133), und `git
    status` schweigt über ignorierte Dateien.

    Im Zweifel False: Ein git-Fehler, ein Pfad außerhalb des Repos oder ein absoluter Pfad
    gelten als nicht sauber, damit der Anspruch im Unklaren bestehen bleibt statt zu fallen.
    """
    if not repo or not os.path.isdir(repo):
        return False
    if os.path.isabs(pfad):
        return False
    try:
        getrackt = _git(['ls-files', '--error-unmatch', '--', _pfadmuster(pfad)], repo)
        if getrackt.returncode != 0 or not getrackt.stdout.strip():
            return False
        fertig = _git(['status', '--porcelain', '--untracked-files=all', '--', _pfadmuster(pfad)],
                      repo)
    except Exception:  # noqa: BLE001
        return False
    if fertig.returncode != 0:
        return False
    return fertig.stdout.strip() == ''


# Ergebnis der Ortsbestimmung eines absoluten Pfads.
KEIN_REPO = 'kein-repo'

# So meldet git eine erfolglose Suche nach einem Repo über alle Vorfahren. Ein ungültiger
# Verweis auf das Verwaltungsverzeichnis lautet anders (`not a git repository: '<pfad>'`) und
# zählt deshalb nicht als „kein Repo" (Codex-Befund zu ADR-2026-12-19-092508).
KEIN_REPO_MELDUNG = 'not a git repository (or any'


def _windowsform(pfad: str) -> str:
    """Übersetzt Git-Bash-Pfade unter Windows: `/c/...` in `c:/...`, andere Formen mit einem
    führenden Schrägstrich (etwa `/tmp/...`) über `cygpath -m`, wenn es das gibt. Alles andere
    bleibt; gelingt die Übersetzung nicht, bleibt der Pfad unverändert und gilt im Zweifel."""
    p = pfad.replace('\\', '/')
    if os.name != 'nt' or not p.startswith('/') or p.startswith('//'):
        return p
    if len(p) >= 3 and p[1].isalpha() and p[2] == '/':
        return p[1] + ':' + p[2:]
    try:
        import shutil
        cygpath = shutil.which('cygpath')
        if not cygpath:
            git_exe = shutil.which('git')
            if git_exe:
                kandidat = Path(git_exe).resolve().parents[1] / 'usr' / 'bin' / 'cygpath.exe'
                cygpath = str(kandidat) if kandidat.is_file() else None
        if not cygpath:
            return p
        fertig = subprocess.run([cygpath, '-m', p], capture_output=True, text=True, timeout=20)
        if fertig.returncode == 0 and fertig.stdout.strip():
            return fertig.stdout.strip()
    except Exception:  # noqa: BLE001
        pass
    return p


def ort_von(pfad: str):
    """Ordnet einen absoluten Anspruch ein.

    Liefert (wurzel, relativer_pfad), wenn er in einem git-Arbeitsbaum liegt, KEIN_REPO, wenn
    der nächste existierende Vorfahr in keinem liegt, und None im Zweifel (kein existierender
    Vorfahr, git fehlt, anderer Fehler). Gemessen mit `git rev-parse --show-toplevel`. Für den
    relativen Pfad wird nur das Elternverzeichnis aufgelöst, nicht der letzte Bestandteil: ein
    Symlink wird als Symlink geprüft, nicht als sein Ziel.
    """
    try:
        ziel = Path(_windowsform(pfad))
        if not ziel.is_absolute():
            return None
        vorfahr = ziel if ziel.is_dir() and not ziel.is_symlink() else ziel.parent
        while not vorfahr.exists():
            if vorfahr.parent == vorfahr:
                return None
            vorfahr = vorfahr.parent
        fertig = _git(['rev-parse', '--show-toplevel'], str(vorfahr))
    except Exception:  # noqa: BLE001
        return None
    if fertig.returncode != 0:
        if KEIN_REPO_MELDUNG in (fertig.stderr or ''):
            return KEIN_REPO
        return None
    wurzel = Path(fertig.stdout.strip())
    try:
        rel = (ziel.parent.resolve() / ziel.name).relative_to(wurzel.resolve())
    except Exception:  # noqa: BLE001
        return None
    return str(wurzel), rel.as_posix()


def ist_freizugeben(repo: str, pfad: str) -> bool:
    """True, wenn der Anspruch nichts mehr schützt: relativ und sauber im Repo des Eintrags,
    absolut und sauber im Repo, in dem er liegt, oder absolut in keinem git-Arbeitsbaum."""
    if not os.path.isabs(_windowsform(pfad)):
        return ist_sauber(repo, pfad)
    ort = ort_von(pfad)
    if ort is None:
        return False
    if ort == KEIN_REPO:
        return True
    wurzel, rel = ort
    return ist_sauber(wurzel, rel)


def main() -> int:
    try:
        import sitzungsregister_lib as reg

        session_id = reg.eigene_session_id()
        if not session_id:
            return 0
        kennung = reg.kennung_aus(session_id)
        datei = reg.register_verzeichnis() / ('%s.json' % kennung)
        eintrag = reg._lies_datei(datei)
        # Nur der eigene Eintrag, erkannt an der vollständigen Sitzungskennung: zwei Sitzungen
        # mit denselben ersten sechs Zeichen teilten sonst einen Eintrag.
        if not eintrag or eintrag.get('session_id') not in (None, session_id):
            return 0
        repo = eintrag.get('repo') or ''
        felder = ('ansprueche',) + tuple(getattr(reg, 'SCHWACHE_FELDER', ()))
        pfade = []
        for feld in felder:
            for a in eintrag.get(feld) or []:
                if isinstance(a, str) and a not in pfade:
                    pfade.append(a)
        for pfad in pfade:
            # Ein Glob-Anspruch ("ordner/**") ist keine einzelne Datei; git würde ihn anders
            # auflösen als anspruch_trifft. Solche Ansprüche bleiben stehen.
            if any(z in pfad for z in '*?['):
                continue
            # Deckt ein anderer Anspruch (ein Platzhalter) diesen Pfad mit, bleibt auch dieser
            # stehen: gib_anspruch_frei nähme den deckenden Platzhalter mit und gäbe damit
            # Dateien frei, die hier nie gemessen wurden (Codex-Befund zu ADR-2026-12-19-092508).
            aktuell = reg._lies_datei(datei) or {}
            alle = [a for f in felder for a in aktuell.get(f) or [] if isinstance(a, str)]
            rel = reg.normpfad(pfad, repo)
            if any(a != pfad and reg.anspruch_trifft(a, rel) for a in alle):
                continue
            if ist_freizugeben(repo, pfad):
                try:
                    reg.gib_anspruch_frei(pfad)
                except Exception:  # noqa: BLE001
                    continue
    except Exception:  # noqa: BLE001
        return 0
    return 0


if __name__ == '__main__':
    sys.exit(main())

"""Runs `siboot`, and again into a new build after an update (main.main
answers UPDATED): the old modules are let go and the new build's imported,
in the same Python, as a-Shell runs one command per window. `kept` goes from
one build to the next: what reads the window's lines (one reader, not one
per build), and the view the page is in (bridge.py). `build()` names the
installed build's zip (command.py), None when siboot runs from its source
(tests, a computer)."""

import sys


def run(argv, build=None):
    restarted, kept = False, {}
    try:
        while True:
            if build is not None:
                path = build()
                sys.path[:] = [p for p in sys.path if not (p.endswith(".zip") and "siboot-" in p)]
                sys.path.insert(0, path)
            for name in [m for m in sys.modules if m == "siboot" or m.startswith("siboot.")]:
                del sys.modules[name]
            from siboot import main
            code = main.main(argv, restarted, kept)
            if code != main.UPDATED:
                return code
            restarted = True
    finally:
        # A view no build took, since the new one didn't start: it would stay over a-Shell's terminal.
        own = kept.get("own")
        if own:
            own["close"]()

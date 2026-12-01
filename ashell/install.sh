#!/bin/sh
# siboot for a-Shell (App Store). Paste into a-Shell and press Return:
#   curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/ashell/ashell/install.sh | sh
# then type siboot. BRANCH below is where it downloads from.
#
# Puts siboot (ashell/bin/siboot.zip, checked against SHA256 below) in
# Documents/.siboot/app and the siboot command in Documents/bin, where
# a-Shell looks for commands. Run it again to update; `siboot update` and
# About › Check for updates do the same from siboot.
#
# a-Shell's sh without -c is dash, so a piped script runs as it is. No exit
# (it could close a-Shell's window), no cd (the terminal would stay where it
# went), no python3 -c (a-Shell joins and splits a command's arguments
# again). siboot isn't started from here: it would read this pipe, not the
# terminal. Where raw.githubusercontent.com is blocked, the same file comes
# from jsDelivr; every copy is checked against SHA256 by the Python below,
# before anything in it runs.
SHA256=d6f8382b3f60d35581ef34447d79ceb794252bf9f2b94bcd55bf837ac39cedd8
VERSION=2.0.0
BRANCH=ashell
FILE=ashell/bin/siboot.zip
BASES="${SIBOOT_BASE:-https://raw.githubusercontent.com/FrizzleM/siboot/$BRANCH https://cdn.jsdelivr.net/gh/FrizzleM/siboot@$BRANCH https://fastly.jsdelivr.net/gh/FrizzleM/siboot@$BRANCH https://gcore.jsdelivr.net/gh/FrizzleM/siboot@$BRANCH}"

DOCS="$HOME/Documents"
WORK="$DOCS/.siboot/install"
ok=1
rm -rf "$WORK"
if ! mkdir -p "$WORK" "$DOCS/bin" 2>/dev/null; then
  echo "siboot can't write in $DOCS."
  ok=0
fi
if [ "$ok" = 1 ]; then
  # check.py: the SHA-256 checked, then the build put in place (siboot's
  # modules an earlier run left loaded in a-Shell's Python let go first).
  # Written with dash's own printf: a heredoc fed to cat, an a-Shell
  # command, read the terminal instead, and the line hung (2026-12-01).
  printf '%s\n' \
    'import hashlib' \
    'import sys' \
    '' \
    'path, want, done, base = sys.argv[1:5]' \
    'host = base.split("://")[-1].split("/")[0]' \
    'try:' \
    '    with open(path, "rb") as f:' \
    '        data = f.read()' \
    'except OSError:' \
    '    data = b""' \
    'if not data:' \
    '    print("No answer from %s; trying the next." % host)' \
    'elif hashlib.sha256(data).hexdigest() != want:' \
    '    print("The copy from %s is not the build this install line carries." % host)' \
    'else:' \
    '    for name in [m for m in sys.modules if m == "siboot" or m.startswith("siboot.")]:' \
    '        del sys.modules[name]' \
    '    sys.path.insert(0, path)' \
    '    from siboot import update' \
    '    version = update.place(path, want)' \
    '    with open(done, "w") as f:' \
    '        f.write(version)' \
    '    print("siboot %s is installed." % version)' \
    > "$WORK/check.py"
  echo "Downloading siboot $VERSION..."
  # Each copy is checked, and the next host tried, by what check.py leaves
  # (the done file), not by exit statuses.
  for base in $BASES; do
    if [ ! -f "$WORK/done" ]; then
      rm -f "$WORK/siboot.zip"
      curl -fsSL --connect-timeout 20 -o "$WORK/siboot.zip" "$base/$FILE"
      python3 "$WORK/check.py" "$WORK/siboot.zip" "$SHA256" "$WORK/done" "$base"
    fi
  done
  if [ -f "$WORK/done" ]; then
    echo "Type siboot and press Return to open it."
  else
    echo "Couldn't download siboot. Check the internet"
    echo "connection, wait a few minutes after an"
    echo "update, and paste the line again."
  fi
fi
rm -rf "$WORK"

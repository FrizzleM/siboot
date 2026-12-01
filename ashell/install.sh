#!/bin/sh
# siboot for a-Shell (App Store). Paste into a-Shell and press Return:
#   curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/main/ashell/install.sh | sh
# It installs siboot and opens it. BRANCH below is where it downloads from.
#
# Puts siboot (ashell/bin/siboot.zip, checked against SHA256 below) in
# Documents/.siboot/app and the siboot command in Documents/bin, where
# a-Shell looks for commands. Run it again to update; `siboot update` and
# About › Check for updates do the same from siboot.
#
# a-Shell's sh without -c is dash, so a piped script runs as it is. No exit
# (it could close a-Shell's window), no cd (the terminal would stay where it
# went), no python3 -c (a-Shell joins and splits a command's arguments
# again). siboot is started on the last line, once dash has read the whole
# script: its input is this pipe's end then (or the terminal), and it needs
# none (its page does everything). Where raw.githubusercontent.com is blocked,
# the same file comes from jsDelivr; every copy is checked against SHA256 by
# the Python below, before anything in it runs. SIBOOT_NO_START=1 installs
# without starting it.
SHA256=9c914ce8d5c3a2bcea33dd8078c1303eeb0c0800f5a880b0a5a7a3e4dc61b5e7
VERSION=2.0.0
BRANCH=main
FILE=ashell/bin/siboot.zip
BASES="${SIBOOT_BASE:-https://raw.githubusercontent.com/FrizzleM/siboot/$BRANCH https://cdn.jsdelivr.net/gh/FrizzleM/siboot@$BRANCH https://fastly.jsdelivr.net/gh/FrizzleM/siboot@$BRANCH https://gcore.jsdelivr.net/gh/FrizzleM/siboot@$BRANCH}"

DOCS="$HOME/Documents"
WORK="$DOCS/.siboot/install"
ok=1
installed=0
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
    installed=1
    echo "Next time, just type siboot."
    echo ""
  else
    echo "Couldn't download siboot. Check the internet"
    echo "connection, wait a few minutes after an"
    echo "update, and paste the line again."
  fi
fi
rm -rf "$WORK"
if [ "$installed" = 1 ] && [ -z "$SIBOOT_NO_START" ]; then
  python3 "$DOCS/bin/siboot"
fi

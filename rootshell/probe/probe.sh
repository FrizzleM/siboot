# siboot probe, for rootshell 1.0.17 and later (no WebAssembly). It checks,
# on this iPhone, what a siboot without WebAssembly would need, and changes
# nothing on it:
#   1. rootshell's nc reaches lockdownd through LocalDevVPN.
#   2. Settings lists "Pair with siboot probe" from an announcement nc sends
#      without multicast (unicast to this iPhone's own Wi-Fi address).
#   3. Safari can be siboot's engine, with nc relaying its connections.
#   4. A Safari page keeps running while Settings is in front.
# The results go to ~/.siboot-probe/results.txt and onto the page.
#
# rootshell must keep running behind Settings and Safari: rootshell ›
# Settings › General › Location Diary Mode on, Mode: Session Only. ("Auto
# During Active Sessions" counts SSH and a few commands, which WebAssembly
# programs were, but not a running script.) Then, in a rootshell tab, on
# Wi-Fi with LocalDevVPN connected:
#   sh -c "$(curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/probe/rootshell/probe/probe.sh)"
#
# To try the probe in a simulator: PROBE_BASE, PROBE_DEVICE and
# PROBE_LOCKDOWN replace where the files come from and where lockdownd is;
# PROBE_AUTO=<seconds> announces that long instead of asking the questions.
BASE=${PROBE_BASE:-https://raw.githubusercontent.com/FrizzleM/siboot/probe/rootshell/probe}
DEV=${PROBE_DEVICE:-10.7.0.1}
LOCKDOWN=${PROBE_LOCKDOWN:-62078}
# The port the announcement names (it's in announce-head.bin).
PAIRPORT=50731

# No cd: in a background job (as in a simulator try) rootshell refuses
# programs after a cd, the working directory being the whole app's.
D=~/.siboot-probe
case "$D" in
  /*) ;;
  *) printf '%s\n' "No home folder."; exit 1 ;;
esac
rm -rf "$D"
mkdir "$D" || exit 1

say() { printf '%s\n' "$*"; }
# The size of file $1 in bytes, and its number of lines. rootshell's sh
# runs no pipeline inside $(...), so no `wc -c < f | tr -d ' '`.
size() {
  s=$(wc -c < "$1")
  printf '%s' "${s##* }"
}
lines() {
  s=$(wc -l < "$1")
  printf '%s' "${s##* }"
}
note() {
  printf '%s\n' "$*" >> "$D/results.txt"
  printf '  %s\n' "$*"
}

say "siboot probe"
say "It runs behind Settings and"
say "Safari, so first: rootshell ›"
say "Settings › General › Location"
say "Diary Mode on, Mode: Session Only"
say "(Auto doesn't keep a script"
say "running)."
say "Downloading..."
for f in probe.html query.bin bytes.bin announce-head.bin goodbye-head.bin; do
  if curl -fsSL --connect-timeout 20 -o "$D/$f" "$BASE/$f"; then
    :
  else
    say "Couldn't download $f."
    say "Check the internet connection"
    say "and try again."
    exit 1
  fi
done

# 1. A lockdown QueryType request, and its answer, through nc.
say ""
say "1/4  lockdownd through nc"
if nc -z -w 5 "$DEV" "$LOCKDOWN" 2>/dev/null; then reach=yes; else reach=no; fi
nc -w 5 "$DEV" "$LOCKDOWN" < "$D/query.bin" > "$D/lockdown-reply.bin" 2>/dev/null
n=$(size "$D/lockdown-reply.bin")
if grep -q com.apple.mobile.lockdown "$D/lockdown-reply.bin"; then
  note "1 pass: lockdownd at $DEV:$LOCKDOWN answered ($n bytes)"
elif [ "$reach" = yes ]; then
  note "1 FAIL: connected to $DEV:$LOCKDOWN, but its answer was $n bytes"
else
  note "1 FAIL: no connection to $DEV:$LOCKDOWN. Is LocalDevVPN connected?"
fi
if nc -z -w 3 "$DEV" 49152 2>/dev/null; then
  note "1 info: RemotePairing's port 49152 is open"
else
  note "1 info: port 49152 is closed"
fi

# 2. siboot's announcement, sent unicast. The head files hold all of it but
# the A record's address; its 4 bytes come from bytes.bin, since printf
# writes text and can't write a byte above 127.
say ""
say "2/4  Pair with siboot probe"
ifconfig en0 > "$D/ifconfig.txt" 2>/dev/null
ip=$(awk 'match($0, /inet [0-9]+\.[0-9]+\.[0-9]+\.[0-9]+/) { print substr($0, RSTART + 5, RLENGTH - 5); exit }' "$D/ifconfig.txt")

packet() {
  cat "$D/$1" > "$D/$2"
  rest="$ip."
  for i in 1 2 3 4; do
    o=${rest%%.*}
    rest=${rest#*.}
    tail -c +$((o + 1)) "$D/bytes.bin" | head -c 1 >> "$D/$2"
  done
}

# About three a second (each nc takes a while): mDNSResponder takes a
# unicast announcement only in the first ~3 s of a browse, which Settings
# may start when Developer Mode opens.
blast() {
  while [ -f "$D/blast.on" ]; do
    nc -u -w 0 "$ip" 5353 < "$D/announce.bin" 2>/dev/null
    printf x >> "$D/blast.count"
    sleep 0.1
  done
  nc -u -w 0 "$ip" 5353 < "$D/goodbye.bin" 2>/dev/null
}

# What Settings sends once "Pair with siboot probe" is tapped. Nothing
# answers it, so the pairing fails there.
pairing() { nc -d -l "$PAIRPORT" > "$D/pair-in.bin" 2>/dev/null; }

if [ -z "$ip" ]; then
  note "2 FAIL: no Wi-Fi address (en0). Join Wi-Fi and run the probe again"
else
  packet announce-head.bin announce.bin
  packet goodbye-head.bin goodbye.bin
  printf '' > "$D/blast.on"
  printf '' > "$D/blast.count"
  printf '' > "$D/pair-in.bin"
  t0=$(date +%s)
  blast &
  pairing &
  say ""
  say "rootshell now tells this iPhone"
  say "that a computer called “siboot"
  say "probe” wants to pair, as siboot"
  say "did, but without multicast. With"
  say "Location Diary Mode on (Session"
  say "Only), it keeps doing so behind"
  say "Settings."
  say ""
  say "1. Open Settings › Privacy &"
  say "   Security."
  say "2. Scroll down. Is Developer Mode"
  say "   listed? Open it."
  say "3. At the bottom: is “Pair with"
  say "   siboot probe” listed? If not,"
  say "   go back and open Developer"
  say "   Mode again, up to three times."
  say "4. If it's listed, tap it and"
  say "   enter your passcode. Pairing"
  say "   fails after that (nothing"
  say "   here answers it): expected."
  say ""
  if [ -n "$PROBE_AUTO" ]; then
    # A try with nobody to answer: announce for PROBE_AUTO seconds.
    sleep "$PROBE_AUTO"
    listed=skipped
    devmode=skipped
  else
    say "Then come back here."
    say "Was “Pair with siboot probe”"
    say "listed? (y/n)"
    read -r listed
    say "Was Developer Mode listed in"
    say "Privacy & Security? (y/n)"
    read -r devmode
  fi
  rm -f "$D/blast.on"
  t1=$(date +%s)
  sends=$(size "$D/blast.count")
  pin=$(size "$D/pair-in.bin")
  case "$listed" in
    y*|Y*) note "2 pass: “Pair with siboot probe” was listed" ;;
    skipped) note "2 info: nobody answered (PROBE_AUTO)" ;;
    *) note "2 FAIL: “Pair with siboot probe” wasn't listed" ;;
  esac
  case "$devmode" in
    y*|Y*) note "2 info: Developer Mode was listed" ;;
    skipped) ;;
    *) note "2 info: Developer Mode wasn't listed" ;;
  esac
  if [ "$pin" -gt 0 ]; then
    note "2 pass: Settings connected to rootshell and sent $pin bytes"
  else
    note "2 info: Settings didn't connect to rootshell's port $PAIRPORT"
  fi
  note "2 info: $sends announcements in $((t1 - t0)) s to $ip:5353"
fi

# 3 and 4: the page, and nc carrying everything between it and rootshell.
# rootshell's nc, tail and cat each run in their own thread under
# ios_system, and two of them starting at once can trip each other up: so
# every job started with & is followed by a short sleep. And a page fed by
# `tail -f file | nc -l` can stall when other tails run (seen in a
# simulator), so the page gets every answer from a short, finite nc instead
# (test 3.6 measures the stream on its own).
say ""
say "3/4 and 4/4  Safari"
t=$(date +%s)
B=$((20000 + t % 400 * 20))
CTL=$((B + 1))
RES=$((B + 2))
UP=$((B + 3))
DL=$((B + 4))
STREAM=$((B + 5))
UPF=$((B + 8))

# An HTTP answer for the page, in file $2, with file $1 as its body.
answer() {
  n=$(size "$1")
  printf 'HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: %s\r\nAccess-Control-Allow-Origin: *\r\nCross-Origin-Resource-Policy: cross-origin\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n' "$n" > "$2"
  cat "$1" >> "$2"
}
n=$(size "$D/probe.html")
printf 'HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: %s\r\nCache-Control: no-store\r\nCross-Origin-Opener-Policy: same-origin\r\nCross-Origin-Embedder-Policy: require-corp\r\nConnection: close\r\n\r\n' "$n" > "$D/page.http"
cat "$D/probe.html" >> "$D/page.http"
printf 'HTTP/1.1 204 No Content\r\nAccess-Control-Allow-Origin: *\r\nCross-Origin-Resource-Policy: cross-origin\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n' > "$D/ok.http"
printf 'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nX-Content-Type-Options: nosniff\r\nAccess-Control-Allow-Origin: *\r\nCross-Origin-Resource-Policy: cross-origin\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n' > "$D/stream.txt"
printf '' > "$D/run"
printf '' > "$D/ticks.txt"

page_server() {
  while [ -f "$D/run" ]; do
    nc -l 127.0.0.1 "$B" < "$D/page.http" > /dev/null 2>&1
    sleep 0.1
  done
}
# A connection to lockdownd for the page. What the page sends reaches nc
# through a file that tail follows (tail) or through an nc -l -k (nck);
# lockdownd's answers go to c<n>.down, which the page reads with "read".
relay_tail() {
  tail -c +1 -f "$D/c$1.up" | nc -w 30 "$DEV" "$LOCKDOWN" >> "$D/c$1.down" 2>/dev/null
}
relay_nck() {
  nc -d -l -k 127.0.0.1 "$UPF" | nc -w 30 "$DEV" "$LOCKDOWN" >> "$D/c$1.down" 2>/dev/null
}
# The page's POST, never answered: the page drops it once rootshell has it.
sink() { nc -d -l 127.0.0.1 "$UP" > "$D/up.req" 2>/dev/null; }
serve_back() {
  nc -l 127.0.0.1 "$DL" < "$D/dl.http" > /dev/null 2>&1
}
stream_job() {
  tail -c +1 -f "$D/stream.txt" | nc -l 127.0.0.1 "$STREAM" > /dev/null 2>&1
}
# Waits, up to $2 tries 0.05 s apart, until up.req holds a whole request
# with a $1-byte body: its header ends at the first line that is only "\r".
received() {
  i=0
  got=0
  h=0
  while [ $i -lt "$2" ]; do
    got=$(size "$D/up.req")
    sed '/^.$/q' "$D/up.req" > "$D/head.txt"
    h=$(size "$D/head.txt")
    if [ "$got" -gt "$h" ]; then
      if [ $((got - h)) -ge "$1" ]; then return 0; fi
    fi
    sleep 0.05
    i=$((i + 1))
  done
  return 1
}

# A command from the page is a GET to CTL, /<seq>/<command>/<a>/<b>, which
# nc answers at once with nothing. Its result goes out on RES afterwards, in
# one short answer: the page asks for it until RES takes the connection.
control() {
  while :; do
    nc -w 5 -l 127.0.0.1 "$CTL" < "$D/ok.http" > "$D/req.txt" 2>/dev/null
    line=$(head -n 1 "$D/req.txt")
    # Quoted: rootshell's sh ends a word at a space even inside ${...}.
    p="${line#* }"
    p="${p%% *}"
    p=${p#/}
    seq=${p%%/*}
    p=${p#*/}
    cmd=${p%%/*}
    p=${p#*/}
    a=${p%%/*}
    p=${p#*/}
    b=${p%%/*}
    printf '%s\n' "$seq" > "$D/res.body"
    case "$cmd" in
      hello)
        cat "$D/results.txt" >> "$D/res.body" ;;
      conn)
        printf '' > "$D/c$a.up"
        printf '' > "$D/c$a.down"
        if [ "$b" = nck ]; then
          relay_nck "$a" &
        else
          relay_tail "$a" &
        fi
        sleep 0.3 ;;
      send)
        if [ "$b" = nck ]; then
          nc -w 3 127.0.0.1 "$UPF" < "$D/query.bin" > /dev/null 2>&1
        else
          cat "$D/query.bin" >> "$D/c$a.up"
        fi ;;
      read)
        tail -c +$((b + 1)) "$D/c$a.down" > "$D/chunk.bin"
        cp "$D/chunk.bin" "$D/res.body" ;;
      sink)
        printf '' > "$D/up.req"
        sink &
        sleep 0.3 ;;
      upa)
        # Answered at once, before the page's POST is in: nc sends ok.http
        # as soon as the page connects.
        answer "$D/res.body" "$D/res.http"
        nc -w 10 -l 127.0.0.1 "$RES" < "$D/res.http" > /dev/null 2>&1
        nc -w 10 -l 127.0.0.1 "$UP" < "$D/ok.http" > "$D/up.req" 2>/dev/null
        continue ;;
      got|gotnow)
        # $a: the body's size. $b: back (serve it back on DL) or save.
        # gotnow: nc has finished (upa), so what's there is all there is.
        tries=300
        if [ "$cmd" = gotnow ]; then tries=1; fi
        if received "$a" "$tries"; then ok=whole; else ok=short; fi
        tail -c "$a" "$D/up.req" > "$D/body.bin"
        if [ "$b" = save ]; then
          cat "$D/body.bin" >> "$D/results.txt"
        else
          answer "$D/body.bin" "$D/dl.http"
          serve_back &
          sleep 0.3
        fi
        all=$(size "$D/up.req")
        printf '%s %s %s\n' "$ok" "$all" "$h" >> "$D/res.body" ;;
      stream)
        stream_job &
        sleep 0.3 ;;
      lines)
        for i in 1 2 3 4 5; do
          printf 'line %s\n' "$i" >> "$D/stream.txt"
          sleep 0.2
        done ;;
      tick)
        printf '%s %s\n' "$a" "$(date +%s)" >> "$D/ticks.txt" ;;
      ticks)
        tn=$(lines "$D/ticks.txt")
        printf '%s\n' "$tn" >> "$D/res.body" ;;
      finish)
        answer "$D/res.body" "$D/res.http"
        nc -w 10 -l 127.0.0.1 "$RES" < "$D/res.http" > /dev/null 2>&1
        return 0 ;;
      *)
        continue ;;
    esac
    answer "$D/res.body" "$D/res.http"
    nc -w 10 -l 127.0.0.1 "$RES" < "$D/res.http" > /dev/null 2>&1
  done
}

page_server &
sleep 0.5
url="http://127.0.0.1:$B/"
openurl "$url"
say "Safari opens"
say "$url"
say "(if it doesn't, open it there)."
say "Follow the page. This tab"
say "answers it until the page says"
say "it's done."
control

rm -f "$D/run"
# Lets the page server's nc go, so its loop sees the probe is over.
nc -w 1 127.0.0.1 "$B" < /dev/null > /dev/null 2>&1
say ""
say "Done. The results (also in"
say "~/.siboot-probe/results.txt):"
cat "$D/results.txt"
say ""
say "Copy them from the page (Copy"
say "results) or from here, and send"
say "them back. Then close this tab:"
say "that ends what the probe left"
say "running."

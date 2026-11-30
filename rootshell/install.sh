# siboot for rootshell (App Store). In a rootshell tab:
#   sh -c "$(curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/rootshell/rootshell/install.sh)"
# This is the test line, on the rootshell branch: BRANCH below is where it
# downloads from (main once it's the official line).
# Puts siboot in ~/bin/siboot.wasm, the siboot command in ~/.rootshellrc, and
# runs it. Run it again to update.
#
# rootshell's sh runs a script given with -c, not one piped to it, and its
# interpreter runs no pipeline of programs: so this script has no pipes, no
# loops and no &&. siboot.wasm checks the download against SHA256 (rootshell
# has no sha256sum); where raw.githubusercontent.com is blocked, the same
# file comes from jsDelivr.
SHA256=8885d323fbfe798650791413952cc4cc69f369e8be7354fef6b60a75fdfb0b92
FILE=rootshell/bin/siboot.wasm
BRANCH=rootshell
cd ~ || exit 1
# rootshell holds this tab's curl and mkdir while siboot runs in another tab:
# then only its page opens.
if [ -f .siboot/live ]; then
  if [ -f bin/siboot.wasm ]; then
    if bin/siboot.wasm --join install; then exit 0; fi
  fi
fi
[ -d bin ] || mkdir bin
[ -d .siboot ] || mkdir .siboot
echo "Downloading siboot..."
got=""
if curl -fsL --connect-timeout 20 -o bin/siboot-new.wasm "https://raw.githubusercontent.com/FrizzleM/siboot/$BRANCH/$FILE"; then
  if bin/siboot-new.wasm verify bin/siboot-new.wasm "$SHA256"; then got=yes; fi
fi
if [ -z "$got" ]; then
  echo "Trying jsDelivr..."
  if curl -fsL --connect-timeout 20 -o bin/siboot-new.wasm "https://cdn.jsdelivr.net/gh/FrizzleM/siboot@$BRANCH/$FILE"; then
    if bin/siboot-new.wasm verify bin/siboot-new.wasm "$SHA256"; then got=yes; fi
  fi
fi
if [ -z "$got" ]; then
  if curl -fsL --connect-timeout 20 -o bin/siboot-new.wasm "https://fastly.jsdelivr.net/gh/FrizzleM/siboot@$BRANCH/$FILE"; then
    if bin/siboot-new.wasm verify bin/siboot-new.wasm "$SHA256"; then got=yes; fi
  fi
fi
if [ -z "$got" ]; then
  if curl -fsL --connect-timeout 20 -o bin/siboot-new.wasm "https://gcore.jsdelivr.net/gh/FrizzleM/siboot@$BRANCH/$FILE"; then
    if bin/siboot-new.wasm verify bin/siboot-new.wasm "$SHA256"; then got=yes; fi
  fi
fi
if [ -z "$got" ]; then
  rm -f bin/siboot-new.wasm
  echo "Couldn't download siboot. Check the internet"
  echo "connection, wait a few minutes after an"
  echo "update, and try again."
  exit 1
fi
mv -f bin/siboot-new.wasm bin/siboot.wasm || exit 1
bin/siboot.wasm install || exit 1
. ./.rootshellrc
siboot

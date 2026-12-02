# siboot for rootshell (App Store), discontinued. Its install line was:
#   sh -c "$(curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/main/rootshell/install.sh)"
#
# rootshell 1.0.17 took WebAssembly out, so siboot moved to a-Shell
# (../ashell). This line installs nothing any more and says where siboot
# runs, as BariStore 1.3.0's old lines do. SHA256, FILE and BRANCH stay for
# `siboot update` in an install made before (src/update.rs reads them), which
# keeps finding bin/siboot.wasm here.
#
# rootshell's sh runs a script given with -c, not one piped to it: so this
# script has no pipes, no loops and no &&.
SHA256=85f35d3d48c05e4015f2ecbc413c4b214982605251b38b9b6b38f99bf4cac3a4
FILE=rootshell/bin/siboot.wasm
BRANCH=main
echo "siboot moved to a-Shell: rootshell no longer"
echo "runs it. Get a-Shell or a-Shell mini (free,"
echo "App Store), open it and paste:"
echo ""
echo "curl -fsSL https://raw.githubusercontent.com/FrizzleM/siboot/main/ashell/install.sh | sh"

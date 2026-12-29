#!/bin/zsh
# Build a standalone Atlas.app (Python and every package inside) and a zip to share.
#
#   packaging/build_app.sh            # from the repo, with .venv set up (see SETUP.md)
#
# Output: dist/Atlas.app and dist/Atlas-<version>-macos-arm64.zip
# PyInstaller is installed into build/pyinstaller, not your .venv.
# The app is ad-hoc signed only (no Apple Developer ID), so first-time users open it
# with right-click → Open. Ollama is still installed separately.
set -euo pipefail
cd "$(dirname "$0")/.."
REPO=$PWD
PY=$REPO/.venv/bin/python
VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' packaging/atlas.spec)
[[ -x $PY ]] || { echo "No .venv: follow SETUP.md first."; exit 1; }
# PyInstaller calls lipo. If Xcode is selected but its licence isn't accepted, lipo
# refuses to run; the Command Line Tools have no such licence step, so use them.
if ! lipo -info /bin/ls >/dev/null 2>&1 && [[ -d /Library/Developer/CommandLineTools ]]; then
  export DEVELOPER_DIR=/Library/Developer/CommandLineTools
fi

mkdir -p build
[[ -d build/pyinstaller/PyInstaller ]] || "$PY" -m pip install -q --target build/pyinstaller pyinstaller

# icon: the 1024px PNG → .icns, with macOS's own tools
ICONSET=build/atlas.iconset
rm -rf $ICONSET && mkdir -p $ICONSET
for s in 16 32 128 256 512; do
  sips -z $s $s atlas_icon.png --out $ICONSET/icon_${s}x${s}.png >/dev/null
  sips -z $((s*2)) $((s*2)) atlas_icon.png --out $ICONSET/icon_${s}x${s}@2x.png >/dev/null
done
iconutil -c icns $ICONSET -o packaging/atlas.icns

PYTHONPATH=$REPO/build/pyinstaller "$PY" -m PyInstaller --noconfirm --clean \
  --distpath dist --workpath build/pyinstaller-work packaging/atlas.spec

codesign --force --deep --sign - dist/Atlas.app
ZIP=dist/Atlas-$VERSION-macos-arm64.zip
rm -f $ZIP
ditto -c -k --keepParent dist/Atlas.app $ZIP
echo "Built dist/Atlas.app and $ZIP ($(du -h $ZIP | cut -f1))"

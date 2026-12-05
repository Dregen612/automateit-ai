#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
dest="$HOME/Applications/Relay Workspace Mission Review.app"
if [[ -e "$dest" ]]; then
  if [[ -x "$dest/Contents/MacOS/Relay" ]] &&
     [[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$dest/Contents/Info.plist")" == "local.relay.embeddedworkspace" ]] &&
     /usr/bin/codesign --verify --strict "$dest"; then
    open "$dest"
    exit 0
  fi
  echo "There is already a different or incomplete app at $dest."
  exit 1
fi
if ! xcrun --find swiftc >/dev/null 2>&1; then
  echo "Finish installing Apple’s Command Line Tools, then double-click Update Relay.command again."
  xcode-select --install || true
  exit 1
fi
mkdir -p "$HOME/Applications"
stage=$(mktemp -d "$HOME/Applications/.relay-install.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
app="$stage/Ready.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp Capture.js update.py "$app/Contents/Resources/"
cp Info.plist "$app/Contents/"
/usr/bin/python3 -c 'import plistlib,sys; from pathlib import Path; c=Path(sys.argv[1]); (c/"Resources/Relay.icns").write_bytes(plistlib.loads((c/"Info.plist").read_bytes())["RelayIconData"])' "$app/Contents"
echo "Building Relay Workspace 17. The app will open when it is ready."
MACOSX_DEPLOYMENT_TARGET=13.0 xcrun swiftc -swift-version 5 -O Relay.swift -o "$app/Contents/MacOS/Relay"
codesign --force --sign - "$app"
codesign --verify --strict "$app"
/usr/bin/python3 -c 'import os,sys; os.rename(sys.argv[1],sys.argv[2])' "$app" "$dest"
open -n "$dest"

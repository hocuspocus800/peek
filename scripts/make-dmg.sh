#!/bin/bash
# Package a release build of Peek as a disk image to share: dist/Peek-<version>.dmg
#
#   scripts/make-dmg.sh            build a release from main, then make the .dmg
#   scripts/make-dmg.sh --no-build use the existing release build in dist/
#   PEEK_ARCH=x86_64 scripts/make-dmg.sh
#                                  Intel build (see build.sh): dist-x86_64/Peek-<version>-x86_64.dmg
#
# The window that opens shows Peek next to a shortcut to Applications, on a
# background that says to drag it across, and "How to open Peek.txt" with the
# first-launch steps. dmgbuild (a dev dependency) lays the window out, with the
# settings in packaging/dmg_settings.py: no Finder automation needed.
#
# Peek is signed with the local "Peek Dev" certificate, not an Apple Developer ID,
# so on another Mac Gatekeeper blocks the first open until the user allows it once
# (the text file and the background explain how).
#
# Only from main, with nothing uncommitted (untracked files included) in peek/ or
# packaging/, and only a bundle built from exactly this commit: other branches (such
# as the local-only "personal") and stray files must never end up in a shared copy.
# PEEK_DMG_ANY_BRANCH=1 overrides the branch check; PEEK_DMG_ALLOW_DIRTY=1 allows
# uncommitted work, for trying the disk image out before committing.
set -euo pipefail

BUILD=1
[[ "${1:-}" == "--no-build" ]] && BUILD=0
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [[ "$BRANCH" != "main" && "${PEEK_DMG_ANY_BRANCH:-}" != "1" ]]; then
  echo "make-dmg: on branch \"$BRANCH\"; shared builds come from main only." >&2
  echo "          (switch to main, or set PEEK_DMG_ANY_BRANCH=1 to override)" >&2
  exit 1
fi
ALLOW_DIRTY="${PEEK_DMG_ALLOW_DIRTY:-}"  # 1: also uncommitted work (for trying it out)
if [[ "$ALLOW_DIRTY" != "1" ]]; then
  # py2app bundles everything in peek/: untracked (and ignored) files would ship too.
  if [[ -n "$(git status --porcelain -- peek packaging)" ]]; then
    echo "make-dmg: uncommitted or untracked files in peek/ or packaging/;" >&2
    echo "          commit, remove or \`git stash -u\` them first." >&2
    exit 1
  fi
  if git ls-files --others --ignored --exclude-standard -- peek \
      | grep -vE '(^|/)(__pycache__/|\.DS_Store$)' | grep -q .; then
    echo "make-dmg: ignored files in peek/ would be bundled; remove them first:" >&2
    git ls-files --others --ignored --exclude-standard -- peek \
      | grep -vE '(^|/)(__pycache__/|\.DS_Store$)' >&2
    exit 1
  fi
fi

HOST_ARCH="$(uname -m)"
ARCH="${PEEK_ARCH:-$HOST_ARCH}"
DIST="$ROOT/dist"
SUFFIX=""
if [[ "$ARCH" != "$HOST_ARCH" ]]; then
  DIST="$ROOT/dist-$ARCH"
  SUFFIX="-$ARCH"
fi
APP="$DIST/Peek.app"

if [[ "$BUILD" == 1 ]]; then
  scripts/build.sh release
fi
[[ -d "$APP" ]] || { echo "make-dmg: no $APP; run scripts/build.sh release" >&2; exit 1; }
# An alias build only points at this checkout's sources: useless on another Mac.
if find "$APP" -type l -lname "*$ROOT*" | grep -q .; then
  echo "make-dmg: $APP is an alias build; run scripts/build.sh release" >&2
  exit 1
fi
# A release build of another branch (left in dist/ by --no-build) is refused too.
if [[ -e "$APP/Contents/Resources/lib/python3.13/peek/annotated_pictures.py" ]]; then
  echo "make-dmg: $APP contains personal-build code; rebuild from main" >&2
  exit 1
fi
# The bundle itself, not just this checkout (--no-build may find an old build):
# made from this commit with nothing uncommitted, no tests, no build-machine paths.
PLIST="$APP/Contents/Info.plist"
HEAD="$(git rev-parse HEAD)"
BUILT="$(/usr/libexec/PlistBuddy -c 'Print :PeekBuildCommit' "$PLIST" 2>/dev/null || echo none)"
if [[ "$BUILT" != "$HEAD" && ! ( "$ALLOW_DIRTY" == "1" && "$BUILT" == "$HEAD-dirty" ) ]]; then
  echo "make-dmg: $APP was built from ${BUILT}, not this commit ($HEAD);" >&2
  echo "          run without --no-build to rebuild it." >&2
  exit 1
fi
if [[ -e "$APP/Contents/Resources/lib/python3.13/tests" ]] \
    || /usr/libexec/PlistBuddy -c 'Print :PythonInfoDict:PythonExecutable' "$PLIST" >/dev/null 2>&1; then
  echo "make-dmg: $APP still has tests or build paths inside; rebuild it." >&2
  exit 1
fi
uv run --quiet python "$ROOT/scripts/scrub_bundle.py" "$APP" --check \
  || { echo "make-dmg: $APP contains this Mac's home path; rebuild it." >&2; exit 1; }
codesign --verify --deep --strict "$APP"

VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP/Contents/Info.plist")"
DMG="$DIST/Peek-$VERSION$SUFFIX.dmg"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/peek-dmg.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

echo "==> First-launch notes"
HOWTO="$WORK/How to open Peek.txt"
cat > "$HOWTO" <<'NOTES'
Installing Peek
===============

1. Drag Peek onto the Applications folder in this window.
2. Eject this disk (the eject button next to "Peek" in Finder's sidebar).
3. Open Peek from Applications.

The first time you open it
--------------------------
Peek is not from the App Store and is not notarized by Apple, so macOS blocks
the first open:

- macOS 15 or later: macOS says Peek was not opened. Click Done. Then open
  System Settings > Privacy & Security, scroll down to "Peek was blocked to
  protect your Mac" and click Open Anyway, then Open Anyway again (you may be
  asked for your password).
- macOS 14: right-click (or Control-click) Peek in Applications, choose Open,
  then click Open.

You only need to do this once. After that, Peek opens normally. It lives in the
menu bar (the eye icon), not in the Dock.

Then the Welcome to Peek window walks you through the two permissions it needs
(Screen Recording and Input Monitoring) and connecting an AI provider with your
own account or API key. Peek works on macOS 14 or later.
NOTES

echo "==> Background"
uv run --quiet python "$ROOT/scripts/make-dmg-background.py" "$WORK"
# One TIFF with both sizes, so the background is sharp on Retina displays.
BACKGROUND="$WORK/background.tiff"
tiffutil -cathidpicheck "$WORK/background.png" "$WORK/background@2x.png" -out "$BACKGROUND" \
  >/dev/null 2>&1 || BACKGROUND="$WORK/background.png"

echo "==> Disk image"
rm -f "$DMG"
uv run --quiet dmgbuild -s "$ROOT/packaging/dmg_settings.py" \
  -D app="$APP" -D howto="$HOWTO" -D background="$BACKGROUND" \
  -D volume_icon="$ROOT/packaging/Peek.icns" \
  "Peek" "$DMG"
hdiutil verify -quiet "$DMG"
echo "==> Built $DMG ($(du -h "$DMG" | cut -f1 | tr -d ' '))"

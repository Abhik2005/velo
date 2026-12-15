#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="$(python3 -c "import json; print(json.load(open('$ROOT/package.json'))['version'])")"
VSIX="$ROOT/velo-lang-$VERSION.vsix"

echo "Installing Velo VS Code extension v$VERSION..."

if [ ! -f "$VSIX" ] && command -v python3 >/dev/null 2>&1; then
    echo "Building $VSIX..."
    python3 "$ROOT/pack_vsix.py"
fi

if command -v code >/dev/null 2>&1 && [ -f "$VSIX" ]; then
    if code --install-extension "$VSIX" --force; then
        echo "Installed via 'code --install-extension'. Reload VS Code window to activate."
        exit 0
    fi
fi

TARGET="$HOME/.vscode/extensions/velo.velo-lang-$VERSION"
rm -rf "$HOME/.vscode/extensions/velo.velo-lang-"*
mkdir -p "$TARGET"
cp -R "$ROOT"/. "$TARGET"/
echo "Installed to $TARGET. Reload VS Code window to activate."

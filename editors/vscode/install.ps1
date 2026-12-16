# Installs the Velo VS Code extension. Version is read from package.json.
$root = $PSScriptRoot
$pkg = Get-Content (Join-Path $root "package.json") -Raw | ConvertFrom-Json
$version = $pkg.version
$dest = "$env:USERPROFILE\.vscode\extensions\velo.velo-lang-$version"

Write-Host "Installing Velo VS Code extension v$version..." -ForegroundColor Cyan

# start clean: remove any folder-copy installs of this extension so the two
# install paths never leave duplicates
Get-ChildItem "$env:USERPROFILE\.vscode\extensions" -Directory -Filter "velo.velo-lang-*" |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# Path A: use the official VS Code CLI when available
$vsix = Join-Path $root "velo-lang-$version.vsix"
$code = Get-Command code -ErrorAction SilentlyContinue
if ($code -and (-not (Test-Path $vsix)) -and (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "Building package velo-lang-$version.vsix..." -ForegroundColor Cyan
    & python (Join-Path $root "pack_vsix.py")
}
# Always sync icons/*.svg into <extensions>/icons/ for Material Icon Theme custom associations
foreach ($extRoot in @(
    "$env:USERPROFILE\.vscode\extensions",
    "$env:USERPROFILE\.antigravity-ide\extensions",
    "$env:USERPROFILE\.antigravity\extensions"
)) {
    if (Test-Path $extRoot) {
        $iconsDir = Join-Path $extRoot "icons"
        New-Item -ItemType Directory -Force -Path $iconsDir | Out-Null
        Get-ChildItem (Join-Path $root "icons") -Filter "*.svg" -ErrorAction SilentlyContinue | ForEach-Object {
            Copy-Item -Force $_.FullName (Join-Path $iconsDir $_.Name)
        }
    }
}

if ($code -and (Test-Path $vsix)) {
    & code --install-extension $vsix --force
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Installed via 'code --install-extension'." -ForegroundColor Green
        if (-not (Test-Path "$env:USERPROFILE\.antigravity-ide\extensions") -and -not (Test-Path "$env:USERPROFILE\.antigravity\extensions")) {
            Write-Host "Run 'Developer: Reload Window' to activate." -ForegroundColor Green
            return
        }
    } else {
        Write-Host "VS Code CLI install failed; falling back to folder copy." -ForegroundColor Yellow
    }
}

# Path B: copy this source tree into versioned extensions folders (.vscode fallback and Antigravity dirs if present)
$extRoots = @()
if (-not ($code -and (Test-Path $vsix) -and $LASTEXITCODE -eq 0)) {
    $extRoots += "$env:USERPROFILE\.vscode\extensions"
}
if (Test-Path "$env:USERPROFILE\.antigravity-ide\extensions") {
    $extRoots += "$env:USERPROFILE\.antigravity-ide\extensions"
}
if (Test-Path "$env:USERPROFILE\.antigravity\extensions") {
    $extRoots += "$env:USERPROFILE\.antigravity\extensions"
}
foreach ($extRoot in $extRoots) {
    $targetDir = Join-Path $extRoot "velo.velo-lang-$version"
    Write-Host "Copying to $targetDir" -ForegroundColor Cyan
    New-Item -ItemType Directory -Force -Path $targetDir | Out-Null
    Copy-Item -Recurse -Force (Join-Path $root "*") $targetDir
    Get-ChildItem $extRoot -Directory -Filter "velo.velo-lang-*" |
        Where-Object { $_.FullName -ne $targetDir } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Host "Done! Run 'Developer: Reload Window' in VS Code / Antigravity IDE to activate." -ForegroundColor Green

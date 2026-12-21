# Installs DocKitchen on Windows:
#   powershell -ExecutionPolicy ByPass -c "irm https://github.com/DataKitchen/dockitchen/releases/latest/download/install.ps1 | iex"
# Safe to run again: it upgrades in place. It makes sure Git is there first: when no Git 2.30 or newer is installed,
# it puts a pinned portable MinGit (from Git for Windows' own releases, checked against a pinned SHA-256) in
# %LOCALAPPDATA%\DocKitchen\MinGit. DocKitchen puts that folder on its own PATH; the saved user and system PATH are
# never changed. Then it installs uv if it is missing, then DocKitchen with uv.
# Works in Windows PowerShell 5.1 and PowerShell 7. The body is one script block, so run with `irm ... | iex` in an
# open window it leaves no variables or functions behind.

& {

$DockitchenVersion = "0.5.3"

# Git for Windows v2.56.1.windows.2 (2026-11-30), checked against its release page on 2026-12-21.
$MinGitVersion = "2.56.1"
$MinGitBuild = 2
$MinGitSha256 = @{ "64-bit" = "e9a9cad9be796c049d2bf709aadb728d85615011675b8e0c67548bda66f30d28"; "arm64" = "84ae1d8b39131a6ad363004a3681cc9fa7490ce8eb82bc4f956fa047a2701caf" }

$InstallDir = $env:DOCKITCHEN_INSTALL_DIR
if (-not $InstallDir) { $InstallDir = "$env:LOCALAPPDATA\DocKitchen" }

function Test-DkGitFloor([string]$Text) {
    if ($Text -match 'git version (\d+)\.(\d+)') {
        $major = [int]$Matches[1]
        $minor = [int]$Matches[2]
        return (($major -gt 2) -or (($major -eq 2) -and ($minor -ge 30)))
    }
    return $false
}

function Test-DkSystemGit {
    $git = Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $git) { return $false }
    try {
        $out = (& $git.Source --version 2>$null) | Out-String
    } catch {
        return $false
    }
    return (Test-DkGitFloor $out)
}

function Install-DkMinGit {
    $tag = "$MinGitVersion.windows.$MinGitBuild"
    $label = $MinGitVersion
    if ($MinGitBuild -gt 1) { $label = "$MinGitVersion.$MinGitBuild" }
    $arch = "64-bit"
    if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { $arch = "arm64" }
    $url = "https://github.com/git-for-windows/git/releases/download/v$tag/MinGit-$label-$arch.zip"
    $sha = $MinGitSha256[$arch]
    if ($env:DOCKITCHEN_MINGIT_URL -and $env:DOCKITCHEN_MINGIT_SHA256) {
        $url = $env:DOCKITCHEN_MINGIT_URL
        $sha = $env:DOCKITCHEN_MINGIT_SHA256
    }

    $dir = Join-Path $InstallDir "MinGit"
    $gitExe = Join-Path (Join-Path $dir "cmd") "git.exe"
    $versionFile = Join-Path $dir "VERSION"
    if ((Test-Path -LiteralPath $gitExe) -and (Test-Path -LiteralPath $versionFile)) {
        if ((Get-Content -Raw -LiteralPath $versionFile).Trim() -eq $tag) { return 0 }
    }

    Write-Host "Installing Git for DocKitchen. It goes in $dir and nowhere else."
    $zip = Join-Path ([IO.Path]::GetTempPath()) ("dockitchen-mingit-" + [guid]::NewGuid().ToString() + ".zip")
    try {
        if ($url.StartsWith("file:")) {
            Copy-Item -LiteralPath ([Uri]$url).LocalPath -Destination $zip
        } else {
            Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
        }
    } catch {
        Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
        Write-Host "Could not download Git from $url. Check your connection, then run this line again."
        return 1
    }
    $got = (Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash
    if ($got.ToLowerInvariant() -ne $sha.ToLowerInvariant()) {
        Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
        Write-Host "The Git download did not match what DocKitchen expected. Nothing was installed."
        return 1
    }

    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    $staging = "$dir.new"
    if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
    try {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $staging)
    } catch {
        Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host "Could not unpack Git into $InstallDir ($($_.Exception.Message)). Free some space, then run this line again."
        return 1
    } finally {
        Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
    }
    if (-not (Test-Path -LiteralPath (Join-Path (Join-Path $staging "cmd") "git.exe"))) {
        Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host "The Git download did not match what DocKitchen expected. Nothing was installed."
        return 1
    }
    # Swap the folders by renaming, so a Git in use (an upgrade while DocKitchen runs) never leaves half a copy.
    $old = "$dir.old"
    try {
        if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old -Recurse -Force }
        if (Test-Path -LiteralPath $dir) { Move-Item -LiteralPath $dir -Destination $old }
    } catch {
        Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host "Could not replace the Git in $dir. Stop DocKitchen if it is running, then run this line again."
        return 1
    }
    Move-Item -LiteralPath $staging -Destination $dir
    Remove-Item -LiteralPath $old -Recurse -Force -ErrorAction SilentlyContinue
    Set-Content -LiteralPath $versionFile -Value $tag -Encoding Ascii
    return 0
}

function Install-DkUv {
    Write-Host "Installing uv, which installs DocKitchen and the Python it runs on."
    & powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex" | Out-Host
    # uv's installer puts uv in one of these; it is on PATH in a new terminal, so put it on this run's PATH now.
    # $env:PATH, not $env:Path: one variable on Windows, and the only one pwsh on macOS/Linux reads (the tests run there).
    $dirs = @((Join-Path (Join-Path $env:USERPROFILE ".cargo") "bin"), (Join-Path (Join-Path $env:USERPROFILE ".local") "bin"),
        $env:XDG_BIN_HOME, $env:UV_INSTALL_DIR)
    foreach ($d in $dirs) {
        if ($d) { $env:PATH = $d + [IO.Path]::PathSeparator + $env:PATH }
    }
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Write-Host "uv was installed, but this terminal cannot find it. Open a new terminal, then run this line again."
        return 1
    }
    return 0
}

function Test-DkOnStartPath([string]$Name, [string]$StartPath) {
    # Is $Name on the PATH this script started with? That is the PATH your terminal has; folders added for this run
    # (uv's, when it was just installed) are not on it until you open a new terminal.
    $now = $env:PATH
    try {
        $env:PATH = $StartPath
        return [bool](Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue)
    } finally {
        $env:PATH = $now
    }
}

function Install-DocKitchen {
    $startPath = $env:PATH
    $ErrorActionPreference = "Stop"
    $ProgressPreference = "SilentlyContinue"
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    } catch {
    }

    if (-not (Test-DkSystemGit)) {
        $code = Install-DkMinGit
        if ($code -ne 0) { return $code }
    }
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        $code = Install-DkUv
        if ($code -ne 0) { return $code }
    }
    Write-Host "Installing DocKitchen $DockitchenVersion."
    & uv tool install --upgrade --python 3.12 "dockitchen[anthropic,litellm]==$DockitchenVersion" | Out-Host
    if ($LASTEXITCODE -ne 0) {
        Write-Host "uv could not install DocKitchen. The lines above say why."
        return $LASTEXITCODE
    }
    if (Test-DkOnStartPath "dockitchen" $startPath) {
        Write-Host "Now run: dockitchen start"
    } else {
        & uv tool update-shell | Out-Host
        Write-Host "Open a new terminal, then run: dockitchen start"
    }
    return 0
}

$code = Install-DocKitchen
if ($PSCommandPath) { exit $code }
# Run with `irm ... | iex` in an open window: leave the window open, and say how it went in $LASTEXITCODE.
if ($code -ne 0) { $global:LASTEXITCODE = $code }

}

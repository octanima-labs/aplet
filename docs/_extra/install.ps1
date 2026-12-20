# Install the standalone Aplet executable on Windows.
#
#   irm https://octanima-labs.github.io/aplet/install.ps1 | iex
#
# Environment:
#   APLET_VERSION      release to install, such as 0.2.0 or v0.2.0 (default: latest)
#   APLET_INSTALL_DIR  directory for aplet.exe (default: %LOCALAPPDATA%\Programs\aplet)
#
# The installer needs no Python and no administrator rights. It verifies the
# download against the release's SHA256SUMS, replaces an existing standalone
# Aplet in place (removing the unpacked runtime of the version it replaces),
# and adds the install directory to the user PATH. Re-run it to upgrade.
# Windows on ARM gets the x86_64 executable, which runs under x64 emulation.
# Downloads made here carry no "downloaded from the internet" mark, so
# SmartScreen does not block the unsigned executable.

function Get-Sha256 {
    # .NET instead of Get-FileHash: in Windows PowerShell 5.1, Get-FileHash is a
    # script function that disappears when PSModulePath carries PowerShell 7
    # modules (powershell.exe started from pwsh).
    param([string] $Path)
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        $sha = [System.Security.Cryptography.SHA256]::Create()
        try {
            return ([System.BitConverter]::ToString($sha.ComputeHash($stream))).Replace('-', '')
        } finally {
            $sha.Dispose()
        }
    } finally {
        $stream.Dispose()
    }
}

function Install-Aplet {
    # The installer talks to a person, often through `irm | iex`: Write-Output
    # would mix its messages into the pipeline.
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingWriteHost', '', Justification = 'Interactive installer messages')]
    [CmdletBinding()]
    param()

    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    Set-StrictMode -Version Latest
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $releases = if ($env:APLET_DOWNLOAD_URL) { $env:APLET_DOWNLOAD_URL } else { 'https://github.com/octanima-labs/aplet/releases' }

    $arch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
    if ($arch -notin @('X64', 'Arm64')) {
        throw "No standalone Aplet executable for Windows $arch. Install the Python package instead: pipx install aplet"
    }
    $target = 'x86_64-pc-windows-msvc'

    $installDir = if ($env:APLET_INSTALL_DIR) { $env:APLET_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA 'Programs\aplet' }
    $dest = Join-Path $installDir 'aplet.exe'

    $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("aplet-" + [System.Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $tmp | Out-Null
    try {
        $requested = if ($env:APLET_VERSION) { $env:APLET_VERSION.TrimStart('v') } else { '' }
        $sumsUrl = if ($requested) { "$releases/download/v$requested/SHA256SUMS" } else { "$releases/latest/download/SHA256SUMS" }
        $sumsFile = Join-Path $tmp 'SHA256SUMS'
        try {
            Invoke-WebRequest -Uri $sumsUrl -OutFile $sumsFile -UseBasicParsing
        } catch {
            throw "Could not download ${sumsUrl}: $($_.Exception.Message)"
        }

        # Lines look like "<sha256>  aplet-<version>-<target>.exe".
        $pattern = '^(?<hash>[0-9a-fA-F]{64}) [ *](?<asset>aplet-(?<version>\S+)-' + [regex]::Escape($target) + '\.exe)$'
        $match = Get-Content -Path $sumsFile | ForEach-Object { [regex]::Match($_.Trim(), $pattern) } | Where-Object { $_.Success } | Select-Object -First 1
        if (-not $match) {
            throw "The release has no executable for $target"
        }
        $expected = $match.Groups['hash'].Value
        $asset = $match.Groups['asset'].Value
        $version = $match.Groups['version'].Value
        if ($requested -and $version -ne $requested) {
            throw "SHA256SUMS of v$requested lists $asset"
        }

        $current = ''
        if (Test-Path -Path $dest -PathType Leaf) {
            try { $current = (& $dest --version 2>$null | Out-String).Trim() } catch { $current = '' }
        }
        if ($current -eq $version) {
            Write-Host "Aplet $version is already installed at $dest"
            return
        }

        Write-Host "Downloading Aplet $version for $target"
        $downloadUrl = "$releases/download/v$version/$asset"
        $downloaded = Join-Path $tmp 'aplet.exe'
        try {
            Invoke-WebRequest -Uri $downloadUrl -OutFile $downloaded -UseBasicParsing
        } catch {
            throw "Could not download ${downloadUrl}: $($_.Exception.Message)"
        }
        $actual = Get-Sha256 -Path $downloaded
        if ($actual -ne $expected) {
            throw "Checksum mismatch for $asset (expected $expected, got $actual); nothing was installed"
        }

        New-Item -ItemType Directory -Path $installDir -Force | Out-Null
        if ($current) {
            $installation = $null
            try {
                $installation = ((& $dest info --json 2>$null | Out-String) | ConvertFrom-Json).result.aplet.installation
            } catch {
                $installation = $null
            }
            if ($installation -eq 'standalone') {
                Write-Host "Removing the unpacked runtime of Aplet $current"
                try { & $dest self remove *> $null } catch { Write-Host "Could not remove the runtime of Aplet $current; continuing" }
            }
        }
        Move-Item -Path $downloaded -Destination $dest -Force

        # The first run unpacks the bundled runtime; Windows Defender checks a new
        # executable and scans what it unpacks, which can take up to a minute.
        Write-Host "Preparing the first run; this can take up to a minute while Windows checks it"
        $installed = (& $dest --version | Out-String).Trim()
        if ($LASTEXITCODE -ne 0) {
            throw "$dest was installed but does not run"
        }
        Write-Host "Installed Aplet $installed at $dest"

        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        $entries = if ($userPath) { $userPath -split ';' } else { @() }
        if ($entries -notcontains $installDir) {
            $newPath = if ($userPath) { "$userPath;$installDir" } else { $installDir }
            [Environment]::SetEnvironmentVariable('Path', $newPath, 'User')
            $env:Path = "$env:Path;$installDir"
            Write-Host "Added $installDir to your user PATH. Open a new terminal to use 'aplet'."
        }
    } finally {
        Remove-Item -Path $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

try {
    Install-Aplet
} catch {
    # Run as a file (powershell -File install.ps1): report and exit non-zero.
    # Run through `irm | iex`: rethrow, since `exit` would close the user's window.
    if ($PSCommandPath) {
        Write-Error -ErrorRecord $_ -ErrorAction Continue
        exit 1
    }
    throw
}

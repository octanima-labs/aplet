#!/bin/sh
# Install the standalone Aplet executable on Linux or macOS.
#
#   curl -LsSf https://octanima-labs.github.io/aplet/install.sh | sh
#
# Environment:
#   APLET_VERSION      release to install, such as 0.2.0 or v0.2.0 (default: latest)
#   APLET_INSTALL_DIR  directory for the executable (default: ~/.local/bin)
#
# The installer needs no Python and no administrator rights. It verifies the
# download against the release's SHA256SUMS, replaces an existing standalone
# Aplet in place (removing the unpacked runtime of the version it replaces),
# and never edits shell startup files. Re-run it to upgrade.
set -eu

APLET_REPO="octanima-labs/aplet"
APLET_RELEASES="${APLET_DOWNLOAD_URL:-https://github.com/${APLET_REPO}/releases}"

say() {
    printf 'aplet-installer: %s\n' "$*"
}

fail() {
    printf 'aplet-installer: error: %s\n' "$*" >&2
    exit 1
}

# fetch URL FILE: download URL to FILE with curl or wget.
fetch() {
    if command -v curl > /dev/null 2>&1; then
        curl --proto '=https,http' --fail --location --silent --show-error --output "$2" "$1"
    elif command -v wget > /dev/null 2>&1; then
        wget --quiet --output-document="$2" "$1"
    else
        fail "this installer needs curl or wget"
    fi
}

# sha256_of FILE: print the SHA-256 digest of FILE.
sha256_of() {
    if command -v sha256sum > /dev/null 2>&1; then
        sha256sum "$1" | cut -d ' ' -f 1
    elif command -v shasum > /dev/null 2>&1; then
        shasum -a 256 "$1" | cut -d ' ' -f 1
    elif command -v openssl > /dev/null 2>&1; then
        openssl dgst -sha256 "$1" | sed 's/^.*= *//'
    else
        fail "this installer needs sha256sum, shasum, or openssl to verify the download"
    fi
}

unsupported() {
    printf 'aplet-installer: error: no standalone Aplet executable for %s.\n' "$1" >&2
    printf 'aplet-installer: install the Python package instead: pipx install aplet\n' >&2
    exit 1
}

# is_musl: whether the system C library is musl. glibc hosts can have a musl
# loader too (Debian's musl-tools), so glibc is ruled out first.
is_musl() {
    if ldd --version 2>&1 | grep -qiE 'glibc|gnu libc'; then
        return 1
    fi
    for loader in /lib/ld-musl-*; do
        [ -e "$loader" ] && return 0
    done
    ldd --version 2>&1 | grep -qi musl
}

# detect_target: print the release target for this host, or stop when there is none.
# Linux targets name the C library: <arch>-unknown-linux-gnu or -musl.
detect_target() {
    os="$(uname -s)"
    arch="$(uname -m)"
    case "$os" in
        Linux)
            case "$arch" in
                x86_64 | amd64) arch="x86_64" ;;
                aarch64 | arm64) arch="aarch64" ;;
                *) unsupported "Linux $arch" ;;
            esac
            if is_musl; then
                echo "$arch-unknown-linux-musl"
            else
                echo "$arch-unknown-linux-gnu"
            fi
            ;;
        Darwin)
            # A shell running under Rosetta reports x86_64 on Apple silicon.
            if [ "$arch" = "arm64" ] || [ "$(sysctl -n sysctl.proc_translated 2> /dev/null || echo 0)" = "1" ]; then
                echo "aarch64-apple-darwin"
            else
                unsupported "macOS $arch"
            fi
            ;;
        MINGW* | MSYS* | CYGWIN* | Windows_NT)
            fail "on Windows, run in PowerShell: irm https://octanima-labs.github.io/aplet/install.ps1 | iex"
            ;;
        *) unsupported "$os $arch" ;;
    esac
}

main() {
    target="$(detect_target)"
    install_dir="${APLET_INSTALL_DIR:-$HOME/.local/bin}"
    dest="$install_dir/aplet"

    tmp="$(mktemp -d 2> /dev/null || mktemp -d -t aplet)"
    trap 'rm -rf "$tmp"' EXIT INT TERM

    requested="${APLET_VERSION:-}"
    requested="${requested#v}"
    if [ -n "$requested" ]; then
        sums_url="$APLET_RELEASES/download/v$requested/SHA256SUMS"
    else
        sums_url="$APLET_RELEASES/latest/download/SHA256SUMS"
    fi
    fetch "$sums_url" "$tmp/SHA256SUMS" || fail "could not download $sums_url"

    # Releases published before the Linux executables were named after their
    # C library (such as v0.1.0) list no -linux-gnu: their glibc-based
    # executables are named -linux-musl, after the launcher, and they have no
    # executable for musl hosts.
    if ! grep -Eq '[ *]aplet-[^ ]+-unknown-linux-gnu$' "$tmp/SHA256SUMS"; then
        case "$target" in
            *-unknown-linux-gnu) target="${target%-gnu}-musl" ;;
            *-unknown-linux-musl) unsupported "musl-based Linux (${target%%-*}) in this release" ;;
        esac
    fi

    # Lines look like "<sha256>  aplet-<version>-<target>".
    line="$(grep -E "[ *]aplet-[^ ]+-$target\$" "$tmp/SHA256SUMS" | head -n 1 || true)"
    [ -n "$line" ] || fail "the release has no executable for $target"
    expected="$(echo "$line" | cut -d ' ' -f 1)"
    asset="$(echo "$line" | sed 's/^.*[ *]//')"
    version="${asset#aplet-}"
    version="${version%-"$target"}"
    if [ -n "$requested" ] && [ "$version" != "$requested" ]; then
        fail "SHA256SUMS of v$requested lists $asset"
    fi

    current=""
    if [ -x "$dest" ]; then
        current="$("$dest" --version 2> /dev/null || true)"
    fi
    if [ "$current" = "$version" ]; then
        say "Aplet $version is already installed at $dest"
        return 0
    fi

    say "Downloading Aplet $version for $target"
    download_url="$APLET_RELEASES/download/v$version/$asset"
    fetch "$download_url" "$tmp/aplet" || fail "could not download $download_url"
    actual="$(sha256_of "$tmp/aplet")"
    if [ "$actual" != "$expected" ]; then
        fail "checksum mismatch for $asset (expected $expected, got $actual); nothing was installed"
    fi
    chmod +x "$tmp/aplet"

    mkdir -p "$install_dir" || fail "could not create $install_dir"
    if [ -n "$current" ] && "$dest" info --json 2> /dev/null | grep -Eq '"installation": *"standalone"'; then
        say "Removing the unpacked runtime of Aplet $current"
        "$dest" self remove > /dev/null 2>&1 || say "could not remove the runtime of Aplet $current; continuing"
    fi
    staged="$install_dir/.aplet.$$"
    cp "$tmp/aplet" "$staged" || fail "could not write to $install_dir"
    mv -f "$staged" "$dest" || { rm -f "$staged"; fail "could not replace $dest"; }

    installed="$("$dest" --version)" || fail "$dest was installed but does not run"
    say "Installed Aplet $installed at $dest"

    case ":$PATH:" in
        *":$install_dir:"*) ;;
        *)
            say "$install_dir is not on your PATH. Add it with this line in your shell's startup file:"
            # shellcheck disable=SC2016 # $PATH is printed literally on purpose.
            printf '\n    export PATH="%s:$PATH"\n\n' "$install_dir"
            ;;
    esac
}

main "$@"

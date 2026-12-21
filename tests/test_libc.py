"""C library tokens (``glibc``, ``musl``): detection, key validation, host matching, and the bundled inventory.

Detection reads synthetic ELF images written by the tests, never the real
``/bin/sh``, so every case runs on every OS.
"""

import struct

import pytest
import yaml


MUSL_X86_64 = '/lib/ld-musl-x86_64.so.1'
GLIBC_X86_64 = '/lib64/ld-linux-x86-64.so.2'

ELF_CLASS = {32: 1, 64: 2}
BYTE_ORDER = {'<': 1, '>': 2}
PT_LOAD = 1
PT_INTERP = 3


def elf_image(interpreter: str | None, *, bits: int = 64, order: str = '<') -> bytes:
    """Return an ELF executable header with a ``PT_LOAD`` program header, plus ``PT_INTERP`` for ``interpreter``."""
    word = 'Q' if bits == 64 else 'I'
    header_size, phentsize = (64, 56) if bits == 64 else (52, 32)
    programs = [(PT_LOAD, 0, 0)]
    path = b''
    if interpreter is not None:
        path = interpreter.encode() + b'\0'
        programs.append((PT_INTERP, header_size + phentsize * 2, len(path)))
    ident = b'\x7fELF' + bytes([ELF_CLASS[bits], BYTE_ORDER[order], 1]) + bytes(9)
    header = ident + struct.pack(
        f'{order}HHI{word}{word}{word}IHHHHHH',
        2, 62, 1, 0, header_size, 0, 0, header_size, phentsize, len(programs), 0, 0, 0,
    )
    table = b''
    for p_type, offset, size in programs:
        if bits == 64:
            table += struct.pack(f'{order}IIQQQQQQ', p_type, 4, offset, 0, 0, size, size, 1)
        else:
            table += struct.pack(f'{order}IIIIIIII', p_type, offset, 0, 0, size, size, 4, 1)
    return header + table + path


@pytest.fixture
def detect(modules, monkeypatch, fake_platform, tmp_path):
    """Return ``shell(data)``, which makes ``data`` the system shell of a Linux host that has not detected its C library yet."""
    fake_platform('Linux')
    shell_path = tmp_path.joinpath('bin', 'sh')
    monkeypatch.setattr(modules.utils.Platform, 'SYSTEM_SHELL', shell_path)
    monkeypatch.setattr(modules.utils.Platform, '_libc', None)

    def shell(data: bytes | None) -> None:
        if data is not None:
            shell_path.parent.mkdir(parents=True, exist_ok=True)
            shell_path.write_bytes(data)

    return shell


def confstr(modules, monkeypatch, value):
    """Make ``os.confstr('CS_GNU_LIBC_VERSION')`` return ``value``, or raise it when it is an exception."""

    def fake(name):
        assert name == 'CS_GNU_LIBC_VERSION'
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(modules.utils.os, 'confstr', fake, raising=False)


class TestElfInterpreter:
    @pytest.mark.parametrize('interpreter, bits, order', [
        (MUSL_X86_64, 64, '<'),
        (GLIBC_X86_64, 64, '<'),
        ('/lib/ld-linux-aarch64.so.1', 64, '<'),
        ('/lib64/ld64.so.2', 64, '<'),          # ppc64le
        ('/lib64/ld64.so.1', 64, '>'),          # ppc64 (big endian)
        ('/lib/ld-linux-armhf.so.3', 32, '<'),
        ('/lib/ld.so.1', 32, '>'),              # mips
    ])
    def test_reads_the_interpreter(self, modules, interpreter, bits, order):
        assert modules.utils.elf_interpreter(elf_image(interpreter, bits=bits, order=order)) == interpreter

    def test_static_executable_has_none(self, modules):
        assert modules.utils.elf_interpreter(elf_image(None)) is None

    @pytest.mark.parametrize('length', [3, 20, 64, 100, 64 + 56 * 2 + 5])
    def test_truncated_image_has_none(self, modules, length):
        assert modules.utils.elf_interpreter(elf_image(MUSL_X86_64)[:length]) is None

    @pytest.mark.parametrize('data', [b'', b'#!/bin/sh\necho hi\n', b'MZ\x90\x00' + bytes(60), b'\xcf\xfa\xed\xfe' + bytes(60)])
    def test_not_elf_has_none(self, modules, data):
        assert modules.utils.elf_interpreter(data) is None


class TestHostLibc:
    @pytest.mark.parametrize('interpreter, libc', [
        (MUSL_X86_64, 'musl'),
        ('/lib/ld-musl-aarch64.so.1', 'musl'),
        (GLIBC_X86_64, 'glibc'),
        ('/lib/ld-linux-aarch64.so.1', 'glibc'),
        ('/lib64/ld64.so.2', 'glibc'),
        ('/lib/ld.so.1', 'glibc'),
    ])
    def test_shell_interpreter_names_the_c_library(self, modules, monkeypatch, detect, interpreter, libc):
        detect(elf_image(interpreter))
        confstr(modules, monkeypatch, ValueError('unrecognized configuration name'))

        assert modules.utils.Platform.host_libc() == libc

    def test_musl_shell_wins_over_a_glibc_interpreter(self, modules, monkeypatch, detect):
        # Aplet itself may run on glibc (a glibc Python on a musl host); the system shell decides.
        detect(elf_image(MUSL_X86_64))
        confstr(modules, monkeypatch, 'glibc 2.41')

        assert modules.utils.Platform.host_libc() == 'musl'

    def test_glibc_shell_with_musl_tools_installed(self, modules, monkeypatch, detect, tmp_path):
        tmp_path.joinpath('lib').mkdir()
        tmp_path.joinpath('lib', 'ld-musl-x86_64.so.1').write_bytes(b'')
        detect(elf_image(GLIBC_X86_64))

        assert modules.utils.Platform.host_libc() == 'glibc'
        assert modules.utils.Platform.host_install_tokens() >= {'glibc'}
        assert 'musl' not in modules.utils.Platform.host_install_tokens()

    def test_symlinked_shell_is_followed(self, modules, monkeypatch, detect, tmp_path):
        target = tmp_path.joinpath('busybox')
        target.write_bytes(elf_image(MUSL_X86_64))
        shell = modules.utils.Platform.SYSTEM_SHELL
        shell.parent.mkdir(parents=True)
        try:
            shell.symlink_to(target)
        except OSError:
            pytest.skip('this host cannot create symlinks')

        assert modules.utils.Platform.host_libc() == 'musl'

    def test_static_shell_falls_back_to_confstr(self, modules, monkeypatch, detect):
        detect(elf_image(None))
        confstr(modules, monkeypatch, 'glibc 2.41')

        assert modules.utils.Platform.host_libc() == 'glibc'

    @pytest.mark.parametrize('answer', [ValueError('unrecognized configuration name'), OSError('EINVAL'), None, ''])
    def test_static_shell_without_glibc_is_unknown(self, modules, monkeypatch, detect, answer):
        detect(elf_image(None))
        confstr(modules, monkeypatch, answer)

        assert modules.utils.Platform.host_libc() is None

    def test_missing_shell_and_no_confstr_is_unknown(self, modules, monkeypatch, detect):
        detect(None)
        monkeypatch.delattr(modules.utils.os, 'confstr', raising=False)

        assert modules.utils.Platform.host_libc() is None

    def test_unknown_interpreter_uses_the_fallback(self, modules, monkeypatch, detect):
        detect(elf_image('/system/bin/linker64'))
        confstr(modules, monkeypatch, ValueError('unrecognized configuration name'))

        assert modules.utils.Platform.host_libc() is None

    def test_answer_is_remembered(self, modules, monkeypatch, detect):
        detect(elf_image(MUSL_X86_64))

        assert modules.utils.Platform.host_libc() == 'musl'
        modules.utils.Platform.SYSTEM_SHELL.write_bytes(elf_image(GLIBC_X86_64))
        assert modules.utils.Platform.host_libc() == 'musl'

    @pytest.mark.parametrize('system', ['Darwin', 'Windows'])
    def test_other_systems_have_none(self, modules, monkeypatch, fake_platform, system):
        monkeypatch.setattr(modules.utils.Platform, '_libc', None)
        fake_platform(system)

        def forbidden(*args, **kwargs):
            raise AssertionError('no file is read off Linux')

        monkeypatch.setattr(modules.utils, 'elf_interpreter', forbidden)

        assert modules.utils.Platform.host_libc() is None
        assert modules.utils.Platform._libc is None


class TestKeys:
    @pytest.mark.parametrize('name, tokens', [
        ('glibc', ['glibc']),
        ('musl', ['musl']),
        ('glibc_macos', ['glibc', 'macos']),
        ('musl_arch', ['musl', 'arch']),
        ('glibc_musl', ['glibc', 'musl']),
    ])
    def test_c_library_keys_parse(self, modules, name, tokens):
        assert modules.utils.Platform.installer_tokens(name) == tokens

    @pytest.mark.parametrize('name', ['linux_glibc', 'musl_linux'])
    def test_linux_with_a_c_library_is_rejected(self, modules, name):
        with pytest.raises(ValueError) as exc:
            modules.utils.Platform.installer_tokens(name)

        assert str(exc.value) == f"[-] Installer '{name}' cannot mix 'linux' with C library tokens"

    def test_linux_with_a_distribution_keeps_its_message(self, modules):
        with pytest.raises(ValueError, match="Linux distro-specific tokens"):
            modules.utils.Platform.installer_tokens('linux_debian_glibc')

    def test_linux_glibc_entry_is_invalid(self, modules):
        modules.inventory_path.write_text('### APLET INVENTORY ###\n' + yaml.safe_dump({'apps': {
            'demo': {'installers': {'linux_glibc': [{'cmd': 'true'}]}},
        }}))

        inventory = modules.inventory.AppInventory().load(modules.inventory_path)

        assert inventory.get_app('demo') is None
        [issue] = [issue for issue in inventory.load_issues if issue.kind == 'entry-invalid']
        assert issue.app == 'demo'
        assert "'demo'" in issue.message
        assert "'linux_glibc' cannot mix 'linux' with C library tokens" in issue.message


class TestHostTokens:
    @pytest.mark.parametrize('release, libc, tokens', [
        ({'ID': 'debian'}, 'glibc', {'linux', 'debian', 'glibc'}),
        ({'ID': 'alpine'}, 'musl', {'linux', 'alpine', 'musl'}),
        ({'ID': 'void'}, 'musl', {'linux', 'musl'}),
        ({'ID': 'debian'}, None, {'linux', 'debian'}),
        ({}, None, {'linux'}),
    ])
    def test_linux(self, modules, monkeypatch, fake_platform, host_libc, release, libc, tokens):
        fake_platform('Linux')
        monkeypatch.setattr(modules.utils.platform, 'freedesktop_os_release', lambda: dict(release))
        host_libc(libc)

        assert modules.utils.Platform.host_install_tokens() == tokens

    @pytest.mark.parametrize('system, tokens', [('Darwin', {'macos'}), ('Windows', {'win'})])
    def test_other_systems_are_unchanged(self, modules, fake_platform, host_libc, system, tokens):
        fake_platform(system)
        host_libc('glibc')

        assert modules.utils.Platform.host_install_tokens() == tokens

    @pytest.mark.parametrize('host, key, applies', [
        ({'linux', 'debian', 'glibc'}, 'glibc_macos', True),
        ({'macos'}, 'glibc_macos', True),
        ({'linux', 'alpine', 'musl'}, 'glibc_macos', False),
        ({'linux', 'arch', 'glibc'}, 'musl_arch', True),
        ({'linux', 'musl'}, 'musl_arch', True),
        ({'linux', 'debian', 'glibc'}, 'musl_arch', False),
        ({'linux'}, 'glibc', False),
        ({'linux'}, 'musl', False),
    ])
    def test_keys_match_any_of_their_tokens(self, modules, monkeypatch, host, key, applies):
        monkeypatch.setattr(modules.utils.Platform, 'host_install_tokens', classmethod(lambda cls: set(host)))

        assert modules.inventory.AppInventory()._installer_available(key) is applies


class TestBundledInventory:
    GLIBC_INSTALLERS = {'android-cli': 'glibc', 'brave': 'glibc', 'joplin': 'glibc', 'nodejs': 'glibc_macos'}

    @pytest.fixture
    def inventory(self, modules):
        path = modules.repo_root.joinpath('aplet', 'resources', 'inventory.yml')
        return modules.inventory.AppInventory().load(path, strict=True)

    @pytest.fixture
    def host(self, modules, monkeypatch, fake_platform, host_libc):
        """Return ``pin(release, libc)``: a Linux host with no package manager and nothing installed."""
        fake_platform('Linux')
        monkeypatch.setattr(modules.utils.Platform, 'detect_package_managers', lambda *args, **kwargs: None)
        monkeypatch.setattr(modules.inventory.shutil, 'which', lambda name: None)

        def pin(release: dict, libc: str | None) -> None:
            monkeypatch.setattr(modules.utils.Platform, 'os_release', classmethod(lambda cls: dict(release)))
            host_libc(libc)

        return pin

    @pytest.mark.parametrize('name, key', GLIBC_INSTALLERS.items())
    def test_glibc_only_installers(self, inventory, name, key):
        assert key in inventory.get_app(name).installers

    def test_nodejs_tries_alpine_first(self, inventory):
        assert list(inventory.get_app('nodejs').installers)[:2] == ['alpine', 'glibc_macos']

    def test_android_cli_removal_and_probe_stay_on_linux(self, inventory):
        android = inventory.get_app('android-cli')

        assert list(android.uninstallers) == ['linux']
        assert list(android.probes) == ['linux']

    def test_installers_that_choose_musl_builds_stay_on_linux(self, inventory):
        assert 'linux' in inventory.get_app('opencode').installers
        assert 'macos_linux' in inventory.get_app('hermes-agent').installers

    def test_no_key_mixes_linux_with_a_c_library(self, modules, inventory):
        libc = modules.utils.Platform.LIBC_TOKENS
        keys = [
            key
            for app in inventory.apps
            for scripts in (app.installers, app.uninstallers, app.post_install, app.probes)
            for key in scripts
        ]

        assert not [key for key in keys if 'linux' in key.split('_') and libc & set(key.split('_'))]

    @pytest.mark.parametrize('name, release', [
        ('nodejs', {'ID': 'void'}),         # a musl host other than Alpine
        ('android-cli', {'ID': 'alpine'}),
    ])
    def test_glibc_only_apps_have_no_method_on_musl(self, modules, inventory, host, name, release):
        host(release, 'musl')

        plan = inventory.plan_install(name)

        assert plan.entry(name) is None
        result = plan.result(name)
        assert result.outcome == modules.inventory.Outcome.SKIPPED
        assert result.reason.startswith('no installation method on this host')

    @pytest.mark.parametrize('release, libc, available', [
        ({'ID': 'alpine'}, 'musl', False),
        ({'ID': 'void'}, 'musl', False),
        ({'ID': 'debian'}, 'glibc', True),
    ])
    def test_joplin_installer_follows_the_c_library(self, inventory, host, release, libc, available):
        host(release, libc)
        joplin = inventory.get_app('joplin')

        assert ('glibc' in inventory._ordered_available_methods(joplin)) is available
        entry = inventory.plan_install('joplin').entry('joplin')
        assert (entry is not None and entry.method == 'glibc') is available

    def test_opencode_keeps_its_linux_installer_on_musl(self, inventory, host):
        host({'ID': 'alpine'}, 'musl')

        opencode = inventory.get_app('opencode')

        assert 'linux' in inventory._ordered_available_methods(opencode)
        assert inventory.plan_install('opencode').entry('opencode').method == 'linux'

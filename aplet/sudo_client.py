"""The ``sudo`` and ``doas`` that script steps run during an install or uninstall run.

:func:`aplet.elevation.sudo_shim` puts small wrappers named ``sudo`` (and, on
hosts that elevate through ``doas``, ``doas``) first on ``PATH``. They run this
file with Aplet's interpreter in isolated mode and without :mod:`site`
(``python -I -S``), so it imports nothing but the standard library::

    sudo_client.py sudo-root ARGS...          # Aplet runs as root without sudo
    sudo_client.py sudo-doas SOCKET ARGS...   # sudo, on a host that elevates through doas
    sudo_client.py doas SOCKET ARGS...        # doas itself, on that host

``sudo-root`` translates the ``sudo`` options (:func:`translate`) and runs
the command directly, as another user through ``su`` when ``-u`` names one.
``sudo-doas`` translates them into ``doas`` arguments, and ``doas`` keeps its
arguments; both send them to Aplet's broker on ``SOCKET`` (:func:`broker_run`),
which starts the real ``doas`` as Aplet's own child, because OpenDoas
remembers the password per parent process. The client passes its standard
input, output, and error to the broker and exits with the command's status.

The request is plain bytes (:func:`encode_request`), not JSON: every ``sudo``
call in a script starts this file, and importing :mod:`json` (with :mod:`re`)
would double its start-up time.
"""

import os
import signal
import socket
import struct
import sys


#: ``sudo`` options accepted with no further effect.
IGNORED_OPTIONS = ('-n', '-E', '-H', '-k', '--preserve-env')
HEADER = struct.Struct('!I')
STATUS = struct.Struct('!i')
#: Exit status of a refused ``sudo`` call (as ``sudo`` itself uses).
FAILURE = 1


class Unsupported(Exception):
    """A ``sudo`` call the client cannot run; the message is for the user."""


def parse(args: list[str]) -> tuple[str | None, bool, bool, list[str]]:
    """Split ``sudo`` arguments into ``(user, shell, validate, command)``.

    Options end at the first argument that is not one, or after ``--``.

    Raises:
        Unsupported: An option other than ``-u``, ``-s``, ``-v``, and
            :data:`IGNORED_OPTIONS`; ``-u`` without a user. The message
            names the option and leaves the tool to the caller.
    """
    user, shell, validate = None, False, False
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == '--':
            index += 1
            break
        if arg == '-u':
            if index + 1 >= len(args):
                raise Unsupported('sudo option -u needs a user')
            user = args[index + 1]
            index += 2
            continue
        if arg == '-s':
            shell = True
        elif arg == '-v':
            validate = True
        elif arg in IGNORED_OPTIONS or arg.startswith('--preserve-env='):
            pass
        elif arg.startswith('-'):
            raise Unsupported(f"sudo option {arg} is not supported")
        else:
            break
        index += 1
    return user, shell, validate, args[index:]


def translate(mode: str, args: list[str]) -> list[str] | None:
    """Return what the ``sudo`` call ``args`` runs in ``mode``.

    Args:
        mode: ``doas``: the result is the argument list for ``doas``.
            ``root``: the result is the command to execute directly.
        args: The ``sudo`` arguments.

    Returns:
        The argument list, or ``None`` when nothing needs to run (``-v`` as
        root).

    Raises:
        Unsupported: The call cannot be run; the message names the option
            and the tool.
    """
    where = 'with doas' if mode == 'doas' else 'when Aplet runs as root without sudo'
    try:
        user, shell, validate, command = parse(args)
    except Unsupported as exc:
        raise Unsupported(f"{exc} {where}" if 'not supported' in str(exc) else str(exc)) from None
    if validate:
        return ['true'] if mode == 'doas' else None
    if shell:
        if not command:
            if mode == 'doas':
                return [*(['-u', user] if user else []), '-s']
            command = [os.environ.get('SHELL') or '/bin/sh']
        else:
            command = ['sh', '-c', ' '.join(command)]
    if not command:
        raise Unsupported('sudo needs a command')
    if mode == 'doas':
        return [*(['-u', user] if user else []), *command]
    if user and user != 'root':
        return ['su', '-s', '/bin/sh', '-c', 'exec "$0" "$@"', user, *command]
    return command


def _stream(fd: int) -> int:
    """Return ``fd``, or a ``/dev/null`` descriptor when ``fd`` is closed."""
    try:
        os.fstat(fd)
        return fd
    except OSError:
        return os.open(os.devnull, os.O_RDWR)


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    data = b''
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectionError('Aplet stopped answering')
        data += chunk
    return data


def encode_request(args: list[bytes], cwd: bytes, env: dict[bytes, bytes]) -> bytes:
    """Return the broker request: fields separated by NUL bytes.

    The fields are the number of arguments, the arguments for ``doas``, the
    working directory, then one ``NAME=VALUE`` field per environment
    variable. Values are bytes, so names and values that are not valid
    UTF-8 pass unchanged; none can contain NUL, as in the OS itself.
    """
    entries = [name + b'=' + value for name, value in env.items()]
    return b'\0'.join([str(len(args)).encode(), *args, cwd, *entries])


def decode_request(data: bytes) -> tuple[list[bytes], bytes, dict[bytes, bytes]]:
    """Return ``(args, cwd, env)`` from an :func:`encode_request` request.

    Raises:
        ValueError: The request is malformed.
    """
    fields = data.split(b'\0')
    count = int(fields[0])
    if count < 0 or len(fields) < count + 2:
        raise ValueError('malformed doas request')
    args, cwd = fields[1:count + 1], fields[count + 1]
    env = {}
    for entry in fields[count + 2:]:
        name, separator, value = entry.partition(b'=')
        if not separator:
            raise ValueError('malformed doas request')
        env[name] = value
    return args, cwd, env


def broker_run(socket_path: str, doas_args: list[str]) -> int:
    """Have Aplet's broker run ``doas DOAS_ARGS`` with this process's streams; return its exit status."""
    request = encode_request([os.fsencode(arg) for arg in doas_args], os.getcwdb(), dict(os.environb))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.connect(socket_path)
        socket.send_fds(sock, [HEADER.pack(len(request))], [_stream(0), _stream(1), _stream(2)])
        sock.sendall(request)
        return STATUS.unpack(_recv_exact(sock, STATUS.size))[0]


def _fail(message: str) -> int:
    print(f"aplet: {message}", file=sys.stderr)
    return FAILURE


def main(argv: list[str]) -> int:
    """Run one ``sudo`` or ``doas`` call; see the module docstring for ``argv``."""
    if not argv:
        return _fail('sudo_client needs a mode')
    mode, rest = argv[0], argv[1:]
    try:
        if mode == 'sudo-root':
            command = translate('root', rest)
            if command is None:
                return 0
            try:
                os.execvp(command[0], command)
            except OSError as exc:
                return _fail(f"sudo: {command[0]}: {exc.strerror or exc}")
        if mode in ('sudo-doas', 'doas') and rest:
            socket_path, args = rest[0], rest[1:]
            doas_args = translate('doas', args) if mode == 'sudo-doas' else args
            # Ctrl+C reaches the command through Aplet's process group; leaving early would stop it.
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            try:
                return broker_run(socket_path, doas_args)
            except OSError as exc:
                return _fail(f"cannot reach Aplet to run doas: {exc}")
    except Unsupported as exc:
        return _fail(str(exc))
    return _fail(f"unknown sudo_client mode '{mode}'")


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

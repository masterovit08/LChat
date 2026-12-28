"""One non-interactive shell process group per explicitly requested command."""

import atexit
import os
import selectors
import signal
import socket
import subprocess
import time
from pathlib import Path

from .i18n import tr


TIMEOUT = 120
OUTPUT_LIMIT = 64 * 1024
FLATPAK = os.path.exists("/.flatpak-info")
ENVIRONMENT = "Bash · система"
SHELLS = {
    "Bash": ("/usr/bin/bash", "--noprofile", "--norc", "-c"),
    "Zsh": ("/usr/bin/zsh", "-f", "-c"),
    "fish": ("/usr/bin/fish", "--no-config", "-c"),
    "sh": ("/bin/sh", "-c"),
    "dash": ("/usr/bin/dash", "-c"),
}


def _launcher_env():
    return {key: os.environ[key] for key in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "LANG")
            if key in os.environ}


def available_shells():
    """Check executables on the machine that actually runs the commands."""
    paths = {name: args[0] for name, args in SHELLS.items()}
    if not FLATPAK:
        return [name for name, path in paths.items() if os.path.isfile(path) and os.access(path, os.X_OK)]

    # Probe fixed system paths in one call, without executing the candidates.
    args = ["/usr/bin/flatpak-spawn", "--host", "--watch-bus", "--clear-env", "--directory=/",
            *SHELLS["Bash"], 'for p; do if [[ -f $p && -x $p ]]; then echo "$p"; fi; done',
            "lantern", *paths.values()]
    try:
        result = subprocess.run(args, env=_launcher_env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return []
    found = result.stdout.splitlines()
    return [name for name, path in paths.items() if os.fsencode(path) in found]


def open_host_root():
    """Borrow the host root for one operation in explicit full-storage mode."""
    if not FLATPAK:
        return os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    # Only the fixed helper runs on the host. Model arguments never reach it.
    # All traversal and file operations use the same checked dir_fd code as a folder.
    helper = ("import os,socket; fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY); "
              "socket.send_fds(socket.socket(fileno=0),[b'/'],[fd])")
    args = ["/usr/bin/flatpak-spawn", "--host", "--watch-bus", "--clear-env", "--directory=/",
            "/usr/bin/python3", "-I", "-S", "-c", helper]
    receiver, sender = socket.socketpair()
    with receiver, sender:
        try:
            result = subprocess.run(args, stdin=sender, env=_launcher_env(), timeout=10,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise ValueError("Не удалось открыть хранилище: превышено время ожидания.") from None
        sender.close()
        if result.returncode == 0:
            receiver.settimeout(1)
            _, fds, _, _ = socket.recv_fds(receiver, 1, 1)
            if fds:
                os.set_inheritable(fds[0], False)
                return fds[0]
    raise ValueError("Не удалось открыть хранилище. Проверьте доступ Flatpak к системе и наличие Python 3.9 или новее.")


def host_path(root, fd):
    """Only trust the document portal's synthetic attribute on its own mount."""
    if FLATPAK and any(root.is_relative_to(base) for base in (
            Path("/run/flatpak/doc"), Path(f"/run/user/{os.getuid()}/doc"))):
        try:
            path = os.fsdecode(os.getxattr(fd, "user.document-portal.host-path")).rstrip("\0")
            if os.path.isabs(path) and "\0" not in path:
                return Path(path)
        except OSError:
            pass
        raise ValueError("Не удалось определить путь на компьютере. Выберите папку заново.")
    return root


def _command_env(system_path):
    # Keep application tokens, BASH_ENV and exported functions out of child processes.
    env = {key: os.environ[key] for key in ("HOME", "USER", "LOGNAME", "LANG")
           if key in os.environ}
    env.update(TERM="dumb", NO_COLOR="1")
    if system_path:
        # Automatically allowed read-only commands must resolve to system binaries.
        env["PATH"] = "/usr/bin:/bin"
        return env

    path = "/usr/local/bin:/usr/bin:/bin" if FLATPAK else os.environ.get("PATH") or os.defpath
    for key in ("CARGO_HOME", "RUSTUP_HOME"):
        value = os.environ.get(key, "")
        if os.path.isabs(value) and os.pathsep not in value:
            env[key] = value
    # Desktop launches may miss rustup's PATH entry. The directory can exist
    # only on the host, so don't check its existence inside the sandbox.
    cargo_home = env.get("CARGO_HOME") or os.path.join(env.get("HOME", ""), ".cargo")
    cargo_bin = os.path.join(cargo_home, "bin")
    if os.path.isabs(cargo_bin) and os.pathsep not in cargo_bin and cargo_bin not in path.split(os.pathsep):
        path = cargo_bin + os.pathsep + path
    env["PATH"] = path
    return env


def _launch(workspace, fd, command, system_path, shell_name):
    env = _command_env(system_path)
    if shell_name not in SHELLS or (system_path and shell_name != "Bash"):
        raise ValueError("Недопустимая оболочка.")
    interpreter = SHELLS[shell_name]
    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                   stderr=subprocess.STDOUT, start_new_session=True)
    if not FLATPAK:
        return subprocess.Popen([*interpreter, command], cwd=f"/proc/self/fd/{fd}", env=env, **options)

    root = host_path(workspace.root, fd)
    if root != workspace.host_root:
        raise ValueError("Рабочая папка изменилась. Выберите её заново.")
    args = ["/usr/bin/flatpak-spawn", "--host", "--watch-bus", "--clear-env",
            f"--directory={root}", *(f"--env={k}={v}" for k, v in env.items())]
    # A direct bind mount must refer to the same directory on both sides.
    # A portal mount has its own device/inode; its host path was checked above.
    if root == workspace.root:
        # Use a fixed descriptor through the launcher; close it before user code.
        options["stdin"] = fd
        args.extend([*SHELLS["Bash"], '[[ . -ef /proc/self/fd/0 ]] || '
                     '{ echo "Workspace does not match the host directory" >&2; exit 125; }\n'
                     'exec "$@" </dev/null', "lantern"])
    return subprocess.Popen([*args, *interpreter, command], env=_launcher_env(), **options)


def validate(command):
    if not isinstance(command, str) or not command.strip() or len(command.encode()) > 8192:
        raise ValueError("Нужна непустая команда до 8 КиБ.")
    if any(not c.isprintable() and c not in "\n\t" for c in command):
        raise ValueError("Команда содержит скрытые управляющие символы.")


def _display(data):
    text = data.decode("utf-8", errors="replace")
    return "".join(c if c.isprintable() or c in "\n\t" else f"\\u{ord(c):04x}" for c in text)


def is_read_only(command):
    """Only recognize simple invocations. Shell syntax and unknown programs need approval."""
    words = command.split()
    return (bool(words) and words[0] in {
        "pwd", "ls", "cat", "wc", "head", "tail", "stat", "grep", "echo", "uname",
        "whoami", "id", "true", "false",
    } and all(c.isalnum() or c in " \t./_-+:,=@%*?'\"" for c in command))


def status(result):
    return result.get("stopped") or ("Выполнено" if result["exit_code"] == 0 else "Ошибка")


def transcript(result):
    if result is None:
        return tr("Остановлено")
    text = result["output"].rstrip("\n")
    if result.get("stopped"):
        text = (text + "\n" if text else "") + tr(result["stopped"])
    return text


def run(workspace, command, cancelled, progress=None, timeout=TIMEOUT, *, system_path=False,
        interrupt=None, shell_name="Bash"):
    validate(command)
    if cancelled.is_set():
        return None
    with workspace.directory(()) as fd:
        process = _launch(workspace, fd, command, system_path, shell_name)

    def signal_group(signum=signal.SIGKILL):
        if process.returncode is None:
            try:
                os.killpg(process.pid, signum)
            except ProcessLookupError:
                pass

    atexit.register(signal_group)
    output = bytearray()
    deadline = time.monotonic() + timeout if timeout is not None else None
    next_update = reported = 0
    reason = ""
    try:
        with process.stdout, selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                if cancelled.is_set():
                    reason = "Остановлено"
                    break
                if interrupt is not None and interrupt.is_set():
                    # Ctrl+C targets the foreground process group. Keep draining
                    # stdout while it handles SIGINT, even if it stays alive.
                    interrupt.clear()
                    signal_group(signal.SIGINT)
                if deadline is not None and time.monotonic() >= deadline:
                    reason = "Превышено время выполнения"
                    break
                if progress and reported != len(output) and time.monotonic() >= next_update:
                    progress(_display(output))
                    reported = len(output)
                    next_update = time.monotonic() + .1
                if not selector.get_map():
                    if process.poll() is not None:
                        break
                    cancelled.wait(.05)
                    continue
                if not selector.select(.05):
                    continue
                data = os.read(process.stdout.fileno(), 8192)
                if not data:
                    selector.unregister(process.stdout)
                    continue
                output.extend(data)
                if len(output) > OUTPUT_LIMIT:
                    del output[OUTPUT_LIMIT:]
                    reason = "Превышен лимит вывода (64 КиБ)"
                    break
    finally:
        signal_group()
        process.wait()
        atexit.unregister(signal_group)
    result = {"exit_code": process.returncode, "output": _display(output)}
    if reason:
        result["stopped"] = reason
    return result

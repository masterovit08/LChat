"""Interactive host shells for manual tabs and isolated command execution for agents."""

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


def interactive_launch(workspace, shell_name):
    """Return VTE's cwd, argv and descriptors to transfer to the child."""
    if shell_name not in SHELLS:
        raise ValueError("Недопустимая оболочка.")
    executable = SHELLS[shell_name][0]
    root = workspace.host_root
    direct = root == workspace.root and not workspace.full_access
    argv = []
    if FLATPAK:
        # Inherit the host session's HOME, PATH and XDG directories. The
        # sandbox's configuration directories would hide the user's dotfiles.
        argv = ["/usr/bin/flatpak-spawn", "--host", "--watch-bus", f"--directory={root}",
                "--env=TERM=xterm-256color", "--env=COLORTERM=truecolor"]
        if direct:
            argv.append("--forward-fd=3")

    # VTE can fall back to HOME if chdir fails. Check the directory before
    # loading any startup files. Never interpolate a path into shell code.
    script = """
        if [[ $1 == check ]]; then
            [[ . -ef /proc/self/fd/3 ]] || { echo 'Workspace changed' >&2; exit 125; }
            exec 3<&-
        fi
        shift
        export SHELL="$1"
        cargo="${CARGO_HOME:-$HOME/.cargo}/bin"
        case ":$PATH:" in *":$cargo:"*) ;; *) export PATH="$cargo:$PATH" ;; esac
        exec "$@"
    """
    argv.extend(["/usr/bin/bash", "--noprofile", "--norc", "-p", "-c", script,
                 "lantern", "check" if direct else "host", executable, "-i"])
    fds = []
    if not workspace.full_access:
        with workspace.directory(()) as fd:
            if host_path(workspace.root, fd) != root:
                raise ValueError("Рабочая папка изменилась. Выберите её заново.")
            if direct:
                fds.append(os.dup(fd))
    return "/" if FLATPAK else str(root), argv, fds


def _command_env(system_path):
    # Keep application tokens, BASH_ENV and exported functions out of child processes.
    env = {key: os.environ[key] for key in ("HOME", "USER", "LOGNAME", "LANG")
           if key in os.environ}
    if system_path:
        # Automatically allowed read-only commands must resolve to system binaries.
        env.update(TERM="dumb", NO_COLOR="1", PATH="/usr/bin:/bin")
        return env

    env.update(TERM="xterm-256color", COLORTERM="truecolor")
    if not FLATPAK:
        for key in ("ZDOTDIR", "ENV", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
            if key in os.environ:
                env[key] = os.environ[key]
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


def _configured_command(shell_name, command):
    """Keep shell startup chatter and prompt hooks out of the model's pipe."""
    executable = SHELLS[shell_name][0]
    # fd 4 is the command output pipe. Load the user's interactive startup
    # files first, then redirect only the requested command into that pipe.
    # Keep the command a separate argument, including newlines and quotes.
    # Keep a reference to the checked directory in case a profile runs cd.
    launcher = [*SHELLS["Bash"], 'exec "$@" 4>&1 5<. >/dev/null 2>&1', "lantern", executable, "-i", "-c"]
    if shell_name == "fish":
        script = """
            test . -ef /proc/self/fd/5; or builtin cd (path resolve /proc/self/fd/5); or exit 125
            set -l lantern_command "$argv[1]"
            set -e argv
            begin; eval "$lantern_command"; end >&4 2>&1 4>&- 5<&-
        """
        return [*launcher, script, command]
    # Keep foreground programs in the process group interrupted by Ctrl+C.
    cd = "builtin cd" if shell_name == "Zsh" else "command cd"
    script = f"""
        set +m
        [ . -ef /proc/self/fd/5 ] || {cd} -P /proc/self/fd/5 || exit 125
        lantern_command="$1"
        set --
        (eval "$lantern_command") >&4 2>&1 4>&- 5<&-
    """
    return [*launcher, script, executable, command]


def _launch(workspace, fd, command, system_path, shell_name):
    env = _command_env(system_path)
    if shell_name not in SHELLS:
        raise ValueError("Недопустимая оболочка.")
    if system_path:
        # Automatic read-only approvals must never invoke user-defined aliases.
        invocation = [*SHELLS[shell_name], command]
    else:
        env["SHELL"] = SHELLS[shell_name][0]
        invocation = _configured_command(shell_name, command)
    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                   stderr=subprocess.STDOUT, start_new_session=True)
    if not FLATPAK:
        return subprocess.Popen(invocation, cwd=f"/proc/self/fd/{fd}", env=env, **options)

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
    return subprocess.Popen([*args, *invocation], env=_launcher_env(), **options)


def validate(command):
    if not isinstance(command, str) or not command.strip() or len(command.encode()) > 8192:
        raise ValueError("Нужна непустая команда до 8 КиБ.")
    if any(not c.isprintable() and c not in "\n\t" for c in command):
        raise ValueError("Команда содержит скрытые управляющие символы.")


def _display(data):
    text = data.decode("utf-8", errors="replace")
    return "".join(c if c.isprintable() or c in "\n\t" else f"\\u{ord(c):04x}" for c in text)


def is_read_only(command, shell_name="Bash"):
    """Only recognize simple invocations. Shell syntax and unknown programs need approval."""
    words = command.split()
    # Expansion and quoting rules vary between shells. For non-Bash tabs
    # only plain arguments qualify for automatic execution.
    punctuation = " \t./_-+:,@" + ("%=*?'\"" if shell_name == "Bash" else "")
    return (bool(words) and words[0] in {
        "pwd", "ls", "cat", "wc", "head", "tail", "stat", "grep", "echo", "uname",
        "whoami", "id", "true", "false",
    } and all(c.isalnum() or c in punctuation for c in command))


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

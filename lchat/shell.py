"""One non-interactive Bash process group per explicitly requested command."""

import atexit
import os
import selectors
import signal
import subprocess
import time

from .i18n import tr


TIMEOUT = 120
OUTPUT_LIMIT = 64 * 1024
FLATPAK = os.path.exists("/.flatpak-info")
ENVIRONMENT = "Bash · Flatpak" if FLATPAK else "Bash · система"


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


def run(workspace, command, cancelled, progress=None, timeout=TIMEOUT, *, system_path=False):
    validate(command)
    if cancelled.is_set():
        return None
    # Do not pass application tokens, BASH_ENV or exported functions to the shell.
    env = {key: os.environ[key] for key in ("HOME", "USER", "LOGNAME", "PATH", "LANG")
           if key in os.environ}
    env.update(TERM="dumb", NO_COLOR="1")
    if system_path:
        env["PATH"] = "/usr/bin:/bin"
    with workspace.directory(()) as fd:
        process = subprocess.Popen(
            ["/usr/bin/bash", "--noprofile", "--norc", "-c", command],
            cwd=f"/proc/self/fd/{fd}", env=env, start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )

    def kill_group():
        if process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    atexit.register(kill_group)
    output = bytearray()
    deadline = time.monotonic() + timeout
    next_update = 0
    reason = ""
    try:
        with process.stdout, selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                if cancelled.is_set():
                    reason = "Остановлено"
                    break
                if time.monotonic() >= deadline:
                    reason = "Превышено время выполнения"
                    break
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
                if progress and time.monotonic() >= next_update:
                    progress(_display(output))
                    next_update = time.monotonic() + .1
    finally:
        kill_group()
        process.wait()
        atexit.unregister(kill_group)
    result = {"exit_code": process.returncode, "output": _display(output)}
    if reason:
        result["stopped"] = reason
    return result

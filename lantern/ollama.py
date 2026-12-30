"""Blocking Ollama transport. Calls are made from worker threads."""

import http.client
import json
import socket
import threading
from urllib.parse import urlsplit

from .timeline import turns


DEFAULT_SERVER = "http://127.0.0.1:11434"


class OllamaError(Exception):
    pass


def is_cloud(model):
    return bool(model.get("remote_host") or model.get("remote_model")
                or model.get("name", "").endswith((":cloud", "-cloud")))


def normalize(address):
    address = address.strip()
    if not address or any(c.isspace() for c in address):
        raise ValueError("Укажите адрес сервера, например localhost:11434")
    if "://" not in address:
        address = "http://" + address
    try:
        parts = urlsplit(address)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.query or parts.fragment
                or parts.port == 0 or parts.netloc.endswith(":")):
            raise ValueError
    except ValueError:
        raise ValueError("Нужен адрес HTTP или HTTPS без логина, пароля и параметров.") from None
    path = parts.path.rstrip("/").removesuffix("/api")
    return f"{parts.scheme}://{parts.netloc.lower()}{path}"


def _decode(raw):
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        raise OllamaError("Сервер вернул некорректный JSON. Проверьте адрес Ollama.") from None
    if data.get("error"):
        raise OllamaError(str(data["error"])[:600])
    return data


def _connect(server, timeout):
    url = urlsplit(server)
    cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    return cls(url.hostname, url.port, timeout=timeout), url.path + "/api/"


def _response(conn):
    response = conn.getresponse()
    if response.status != 200:
        body = response.read(4096)
        if body.lstrip().startswith(b"{"):
            _decode(body)
        raise OllamaError(f"HTTP {response.status} · {response.reason}")
    return response


def models(server):
    conn, path = _connect(server, 8)
    try:
        conn.request("GET", path + "tags")
        with _response(conn) as response:
            rows = _decode(response.read(8 * 1024 * 1024)).get("models")
        if not isinstance(rows, list):
            raise OllamaError("Нет списка моделей. Проверьте адрес Ollama.")
        return {row["name"]: row for row in rows
                if isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"]}
    finally:
        conn.close()


def running_context(server, model):
    """Return the loaded window size, not the model's training limit."""
    conn, path = _connect(server, 4)
    try:
        conn.request("GET", path + "ps")
        with _response(conn) as response:
            rows = _decode(response.read(8 * 1024 * 1024)).get("models")
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and model in (row.get("name"), row.get("model")):
                    size = row.get("context_length")
                    if type(size) is int and 0 < size < 2**63:
                        return size
    except (OSError, http.client.HTTPException, OllamaError):
        return None
    finally:
        conn.close()


def model_features(server, model):
    """Keep only the capabilities and thinking controls from /api/show."""
    conn, path = _connect(server, 8)
    try:
        conn.request("POST", path + "show", json.dumps({"model": model}).encode(),
                     {"Content-Type": "application/json"})
        with _response(conn) as response:
            data = _decode(response.read(8 * 1024 * 1024))
        features = {}
        if isinstance(data.get("capabilities"), list):
            features["capabilities"] = data["capabilities"]
        if isinstance(data.get("thinking"), dict):
            features["thinking"] = data["thinking"]
        return features
    finally:
        conn.close()


def supports_tools(info):
    values = info.get("capabilities")
    return isinstance(values, list) and "tools" in values


def thinking_default(info):
    """Return the model's initial switch state, or None when thinking isn't supported."""
    meta = info.get("thinking")
    if isinstance(meta, dict) and isinstance(meta.get("values"), list):
        if not any(v is True or isinstance(v, str) and v for v in meta["values"]):
            return None
        return meta.get("default") not in (False, "off", "none")
    capabilities = info.get("capabilities")
    if isinstance(capabilities, list) and "thinking" in capabilities:
        return True
    return None


def payload(model, messages, settings, *, think=None):
    history = []
    if settings["system"].strip():
        history.append({"role": "system", "content": settings["system"].strip()})
    for msg in messages:
        if msg["role"] == "assistant":
            history.extend({"role": role, "content": text} for role, text in turns(msg) if text)
            continue
        row = {"role": msg["role"], "content": msg["content"]}
        for file in msg.get("files", []):
            if "image" in file:
                row.setdefault("images", []).append(file["image"])
            elif "binary" in file:
                row["content"] += f'\n\n--- {file["name"]} (Base64) ---\n{file["binary"]}'
            else:
                row["content"] += f'\n\n--- {file["name"]} ---\n{file["text"]}'
        if row["content"] or row.get("images"):
            history.append(row)
    options = {"temperature": settings["temperature"]}
    if settings["context"]:
        options["num_ctx"] = settings["context"]
    body = {"model": model, "messages": history, "options": options, "stream": True}
    if think is not None:
        body["think"] = think
    return body


def error_text(exc):
    if isinstance(exc, ConnectionRefusedError):
        return "Сервер недоступен. Проверьте адрес и убедитесь, что Ollama запущена."
    if isinstance(exc, TimeoutError):
        return "Сервер не ответил вовремя. Повторите попытку."
    if isinstance(exc, socket.gaierror):
        return "Не удалось найти сервер. Проверьте имя и подключение к сети."
    return str(exc)[:600] or "Соединение прервано."


class Stream:
    """Only the main thread consumes events. Closing the socket interrupts a pending read."""

    def __init__(self):
        self.cancelled = threading.Event()
        self.sock = None

    def cancel(self):
        self.cancelled.set()
        sock = self.sock
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def run(self, server, body, emit):
        conn, path = _connect(server, 12)
        try:
            data = json.dumps(body, ensure_ascii=False).encode()
            conn.connect()
            self.sock = conn.sock
            self.sock.settimeout(300)
            if self.cancelled.is_set():
                return
            conn.request("POST", path + "chat", data, {"Content-Type": "application/json"})
            with _response(conn) as response:
                for line in response:
                    if self.cancelled.is_set():
                        return
                    if not line.strip():
                        continue
                    event = _decode(line)
                    msg = event.get("message", {})
                    if not isinstance(msg, dict) or not all(
                        isinstance(msg.get(k, ""), str) for k in ("thinking", "content")
                    ):
                        raise OllamaError("Неверный формат сообщения от Ollama.")
                    if msg.get("tool_calls") and not body.get("tools"):
                        raise OllamaError("Модель запросила инструмент, но агентский режим выключен.")
                    emit(event)
                    if event.get("done"):
                        return
            if not self.cancelled.is_set():
                raise OllamaError("Соединение прервалось до завершения ответа.")
        finally:
            self.sock = None
            conn.close()

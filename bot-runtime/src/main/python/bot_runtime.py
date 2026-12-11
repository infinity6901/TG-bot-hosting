"""Helpers available to hosted Python bots.

Usage from a user script::

    import bot_runtime

    while not bot_runtime.should_stop():
        ...  # do work

    # Optional: register an object with a stop() method (e.g. a long-polling client),
    # so the host can shut it down immediately when the bot is switched off.
    # bot_runtime.register(bot)

Environment variables provided per bot: ``BOT_ID``, ``BOT_NAME``, ``BOT_WORK_DIR``,
``BOT_DATA_DIR`` and ``BOT_EXTRA_DIR`` paths, and every key from the bot's ``.env`` file.
``BOT_DATA_DIR`` and ``BOT_EXTRA_DIR`` point into the companion app's private workspace, so normal
Python file and SQLite APIs work there. Use ``http_request`` for network access: the companion has
no Internet permission and requests are brokered by the scheduler app.
"""

import bot_host
import base64
import json
import os


def _bridge():
    return bot_host._current_bridge()


def should_stop():
    """True once the user (or the host) has requested this bot to stop."""
    return bot_host.should_stop()


def register(bot_object):
    """Registers an object whose ``stop()`` method is called when the bot is stopped."""
    bot_host._register(bot_object)


def log(text, level="INFO"):
    """Writes a line to the bot's in-app log console."""
    bot_host.log(text, level)


def data_dir():
    return bot_host.data_dir()


def work_dir():
    return bot_host.work_dir()


def read_data(path, binary=False):
    """Read a file from this bot's persistent runtime workspace.

    The bot name is interpreted as a relative path. Parent traversal and absolute paths are
    rejected if the resolved path escapes the data directory. Text uses UTF-8 unless ``binary=True``.
    """
    target = _data_path(path)
    mode = "rb" if binary else "r"
    kwargs = {} if binary else {"encoding": "utf-8"}
    with open(target, mode, **kwargs) as handle:
        content = handle.read()
    return content


def write_data(path, content, append=False):
    """Write text or bytes to this bot's persistent runtime workspace."""
    target = _data_path(path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if isinstance(content, str):
        with open(target, "a" if append else "w", encoding="utf-8") as handle:
            handle.write(content)
    else:
        with open(target, "ab" if append else "wb") as handle:
            handle.write(bytes(content))


def delete_data(path):
    """Delete a file or directory from this bot's runtime workspace."""
    target = _data_path(path)
    if os.path.isdir(target):
        import shutil
        shutil.rmtree(target)
    elif os.path.exists(target):
        os.remove(target)


def _data_path(path):
    """Resolve a relative path inside this bot's data directory."""
    root = os.path.realpath(data_dir())
    target = os.path.realpath(os.path.join(root, str(path)))
    if os.path.commonpath((root, target)) != root:
        raise ValueError("Data path escapes this bot's data directory")
    return target


def http_request(method, url, headers=None, body=None, timeout=15.0):
    """Make a bounded HTTPS request through the host's network capability.

    Returns ``{"status": int, "headers": dict, "body": bytes}``. Redirects are returned to the
    caller instead of followed automatically so credentials are not forwarded to another host.
    """
    headers_json = json.dumps(headers or {})
    if body is None:
        encoded_body = ""
    elif isinstance(body, str):
        encoded_body = base64.b64encode(body.encode("utf-8")).decode("ascii")
    else:
        encoded_body = base64.b64encode(bytes(body)).decode("ascii")
    timeout_ms = int(max(1.0, min(float(timeout), 60.0)) * 1000)
    response = json.loads(_bridge().httpRequest(
        str(method), str(url), headers_json, encoded_body, timeout_ms
    ))
    response["body"] = base64.b64decode(response.get("body", ""))
    return response

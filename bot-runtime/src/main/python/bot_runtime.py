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
Python file and SQLite APIs work there. Use ``bot_runtime.http_request`` for HTTPS access to
allowed destinations, or ``bot_runtime.telegram`` to call the Telegram Bot API: the host resolves
the bot token, so the token never travels into the companion process.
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


# Best-effort per-bot disk quota for writes made through this API. It compares the bytes actually
# present in the data directory (so rewriting one file does not accumulate). Raw ``open()`` calls
# bypass it (and true per-app quotas are not available to a normal Android app), so this is
# defense in depth rather than a hard boundary. The companion workspace archive is additionally
# capped at 32 MiB on import (PythonRuntimeService.MAX_ARCHIVE_BYTES).
_MAX_BOT_DISK_BYTES = 32 * 1024 * 1024

# Request bodies cross Binder as base64 text (4/3 the size, 2 bytes per char in a Parcel) and the
# whole transaction buffer is about 1 MiB, so larger bodies would fail with TransactionTooLarge.
_MAX_HTTP_BODY_BYTES = 192 * 1024


def _tree_size(root):
    total = 0
    for base, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += os.lstat(os.path.join(base, name)).st_size
            except OSError:
                pass
    return total


def _enforce_disk_quota(target, added, append):
    root = os.path.realpath(data_dir())
    used = _tree_size(root)
    replaced = 0
    if not append:
        try:
            replaced = os.lstat(target).st_size
        except OSError:
            replaced = 0
    if used - replaced + added > _MAX_BOT_DISK_BYTES:
        raise OSError("Bot workspace disk quota exceeded")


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
    payload = content.encode("utf-8") if isinstance(content, str) else bytes(content)
    _enforce_disk_quota(target, len(payload), append)
    with open(target, "ab" if append else "wb") as handle:
        handle.write(payload)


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
        raw_body = b""
    elif isinstance(body, str):
        raw_body = body.encode("utf-8")
    else:
        raw_body = bytes(body)
    if len(raw_body) > _MAX_HTTP_BODY_BYTES:
        raise ValueError("HTTP request body exceeds %d KiB" % (_MAX_HTTP_BODY_BYTES // 1024))
    encoded_body = base64.b64encode(raw_body).decode("ascii") if raw_body else ""
    timeout_ms = int(max(1.0, min(float(timeout), 60.0)) * 1000)
    response = json.loads(_bridge().httpRequest(
        str(method), str(url), headers_json, encoded_body, timeout_ms
    ))
    response["body"] = base64.b64decode(response.get("body", ""))
    return response


def telegram(method, **params):
    """Call the Telegram Bot API for this bot.

    The scheduler host resolves the bot's token, so the token never travels into the companion
    process. Returns the decoded JSON response from the Telegram API, e.g.::

        response = bot_runtime.telegram("sendMessage", chat_id="123456789", text="hello")
        print(response.get("ok"))
    """
    params_json = json.dumps(params)
    response = json.loads(_bridge().telegramCall(str(method), params_json))
    return response

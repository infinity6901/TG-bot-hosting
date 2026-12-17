"""Host-side Python runtime for user bot scripts (Chaquopy).

Each hosted bot runs on its own Python thread. Process-global state is isolated as far as CPython
allows:

* ``os.environ`` is replaced once with a proxy which layers a *thread-local* overlay over the real
  environment, so two bots that both read ``os.getenv("BOT_TOKEN")`` never see each other's values.
* ``sys.stdout`` / ``sys.stderr`` are replaced with thread-aware line proxies which forward a bot's
  ``print()`` / ``logging`` output to that bot's in-app console (and fall back to logcat when the
  writing thread is not a bot).
* Each run gets its own stop event, registry entry and script directory on ``sys.path``.

User scripts are executed with ``__name__ == "__main__"`` so both plain top-level code and
``if __name__ == "__main__":`` entry points work.
"""

import builtins
import collections.abc
import json
import os
import socket
import sys
import threading
import time
import traceback

_tls = threading.local()
_lock = threading.Lock()
_bots = {}  # bot_id -> list of run entries; a restart may briefly overlap with the old thread
_proxy_installed = False
_io_installed = False
_socket_timeout_set = False

HARD_STOP_DELAY_SEC = 2.0
FORCE_EXIT_VERIFY_SEC = 2.0

# bot_id -> cooperative stop Event, visible to the bot script and every thread it spawns as
# ``builtins._BOT_STOP_EVENTS[bot_id]`` (set first when Stop is requested).
if not hasattr(builtins, "_BOT_STOP_EVENTS"):
    builtins._BOT_STOP_EVENTS = {}
_thread_hook_installed = False
_start_lock = threading.Lock()  # serialises "no old instance alive" check + registration
DEFAULT_SOCKET_TIMEOUT_SEC = 35.0


# --------------------------------------------------------------------------------------------
# Environment isolation
# --------------------------------------------------------------------------------------------

class _EnvProxy(collections.abc.MutableMapping):
    """``os.environ`` replacement with a per-thread overlay.

    Threads started by a bot inherit that bot's overlay (copied into ``thread._bot_env`` when the
    thread is created), so ``os.getenv`` behaves the same in helper threads as on the run thread.
    """

    def __init__(self, base):
        self._base = base

    def _overlay(self):
        overlay = getattr(_tls, "env_overlay", None)
        if overlay is not None:
            return overlay
        thread = threading.current_thread()
        if getattr(thread, "_bot_id", None) is not None:
            return getattr(thread, "_bot_env", None)
        return None

    def _effective(self):
        overlay = self._overlay()
        if not overlay:
            return self._base
        merged = dict(self._base)
        merged.update(overlay)
        return merged

    def __getitem__(self, key):
        return self._effective()[key]

    def __setitem__(self, key, value):
        overlay = self._overlay()
        if overlay is not None:
            overlay[key] = value
        else:
            self._base[key] = value

    def __delitem__(self, key):
        overlay = self._overlay()
        if overlay is not None and key in overlay:
            del overlay[key]
        else:
            del self._base[key]

    def __contains__(self, key):
        return key in self._effective()

    def __iter__(self):
        return iter(self._effective())

    def __len__(self):
        return len(self._effective())

    def __repr__(self):
        return repr(self._effective())

    def get(self, key, default=None):
        return self._effective().get(key, default)

    def keys(self):
        return self._effective().keys()

    def values(self):
        return self._effective().values()

    def items(self):
        return self._effective().items()

    def setdefault(self, key, default=None):
        effective = self._effective()
        if key in effective:
            return effective[key]
        self[key] = default
        return default

    def pop(self, key, *args):
        overlay = self._overlay()
        if overlay is not None and key in overlay:
            return overlay.pop(key)
        return self._base.pop(key, *args)

    def update(self, *args, **kwargs):
        for key, value in dict(*args, **kwargs).items():
            self[key] = value

    def clear(self):
        overlay = self._overlay()
        if overlay is not None:
            overlay.clear()
        else:
            self._base.clear()

    def copy(self):
        return dict(self._effective())

    def __or__(self, other):
        if not isinstance(other, collections.abc.Mapping):
            return NotImplemented
        merged = self.copy()
        merged.update(other)
        return merged

    def __ror__(self, other):
        if not isinstance(other, collections.abc.Mapping):
            return NotImplemented
        merged = dict(other)
        merged.update(self._effective())
        return merged

    def __ior__(self, other):
        self.update(other)
        return self


# --------------------------------------------------------------------------------------------
# Thread-aware stdout / stderr
# --------------------------------------------------------------------------------------------

class _StreamProxy(object):
    """Replacement for ``sys.stdout`` / ``sys.stderr`` which routes bot output per thread."""

    def __init__(self, base, level):
        self._base = base
        self._level = level

    def _sink(self):
        return _current_sink()

    def _buffer(self):
        buf = getattr(_tls, "stream_buffers", None)
        if buf is None:
            buf = {}
            _tls.stream_buffers = buf
        buffered = buf.get(self._level)
        if buffered is None:
            buffered = []
            buf[self._level] = buffered
        return buffered

    def write(self, text):
        sink = self._sink()
        if sink is None:
            return self._base.write(text)
        if not isinstance(text, str):
            text = str(text)
        buffered = self._buffer()
        buffered.append(text)
        pending = "".join(buffered)
        del buffered[:]
        if "\n" not in pending:
            buffered.append(pending)
            return len(text)
        lines = pending.split("\n")
        tail = lines.pop()
        for line in lines:
            self._emit(sink, line.rstrip("\r"))
        if tail:
            buffered.append(tail)
        return len(text)

    def _emit(self, sink, line):
        try:
            sink.log(self._level, line)
        except Exception:
            pass

    def flush(self):
        sink = self._sink()
        if sink is None:
            return self._base.flush()
        buffered = self._buffer()
        if buffered:
            pending = "".join(buffered)
            del buffered[:]
            if pending:
                self._emit(sink, pending.rstrip("\r\n"))
        try:
            self._base.flush()
        except Exception:
            pass

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def isatty(self):
        return False

    def fileno(self):
        return self._base.fileno()

    @property
    def buffer(self):
        return getattr(self._base, "buffer", self._base)

    @property
    def encoding(self):
        return "utf-8"

    @property
    def errors(self):
        return "replace"


def _install_proxy():
    global _proxy_installed
    if _proxy_installed:
        return
    if not isinstance(os.environ, _EnvProxy):
        os.environ = _EnvProxy(os.environ)
    _proxy_installed = True


def _install_io():
    global _io_installed, _socket_timeout_set
    if _io_installed:
        return
    if not isinstance(sys.stdout, _StreamProxy):
        sys.stdout = _StreamProxy(sys.stdout, "STDOUT")
    if not isinstance(sys.stderr, _StreamProxy):
        sys.stderr = _StreamProxy(sys.stderr, "STDERR")
    _io_installed = True
    if not _socket_timeout_set:
        try:
            socket.setdefaulttimeout(DEFAULT_SOCKET_TIMEOUT_SEC)
            _socket_timeout_set = True
        except Exception:
            pass


# --------------------------------------------------------------------------------------------
# Logging helpers
# --------------------------------------------------------------------------------------------

def _current_env():
    overlay = getattr(_tls, "env_overlay", None)
    if overlay:
        return overlay
    return getattr(threading.current_thread(), "_bot_env", {}) or {}


def _should_stop():
    event = getattr(_tls, "stop_event", None)
    if event is None:
        # Child thread spawned by a bot: resolve its bot through the _bot_id tag.
        bot_id = getattr(threading.current_thread(), "_bot_id", None)
        if bot_id is not None:
            event = builtins._BOT_STOP_EVENTS.get(bot_id)
    return bool(event is not None and event.is_set())


def _current_sink():
    """The in-app log sink of the current bot: run thread first, then threads it spawned."""
    sink = getattr(_tls, "sink", None)
    if sink is not None:
        return sink
    return getattr(threading.current_thread(), "_bot_sink", None)


def _log(level, text):
    sink = _current_sink()
    line = str(text)
    if sink is not None:
        try:
            sink.log(str(level), line)
            return
        except Exception:
            pass
    stream = sys.stderr if str(level) in ("ERROR", "STDERR") else sys.stdout
    try:
        stream.write("[%s] %s\n" % (level, line))
        stream.flush()
    except Exception:
        pass


# --------------------------------------------------------------------------------------------
# Public helpers (also exposed via bot_runtime / import bot_host)
# --------------------------------------------------------------------------------------------

def should_stop():
    """True once the user (or the host) has requested this bot to stop."""
    return _should_stop()


def data_dir():
    return _current_env().get("BOT_DATA_DIR", "bot://data/")


def work_dir():
    return _current_env().get("BOT_WORK_DIR", "bot://work/")


def _current_bridge():
    bridge = getattr(_tls, "host_bridge", None)
    if bridge is None:
        bridge = getattr(threading.current_thread(), "_bot_host_bridge", None)
    if bridge is None:
        raise RuntimeError("Host capability bridge is unavailable outside a running bot")
    return bridge


def log(text, level="INFO"):
    """Writes a line to the bot's in-app log console."""
    _log(level, text)


def _register(bot_object):
    entry = getattr(_tls, "entry", None)
    if entry is not None:
        entry["obj"] = bot_object


# --------------------------------------------------------------------------------------------
# Run / stop
# --------------------------------------------------------------------------------------------

# --------------------------------------------------------------------------------------------
# Per-bot thread tracking
# --------------------------------------------------------------------------------------------

def _install_thread_hook():
    """Tags every Thread with the ``_bot_id`` of the thread that created it (once per process)."""
    global _thread_hook_installed
    if _thread_hook_installed:
        return
    original_init = threading.Thread.__init__

    def tagged_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        try:
            parent = threading.current_thread()
            self._bot_id = getattr(parent, "_bot_id", None)
            self._bot_env = dict(getattr(_tls, "env_overlay", None) or
                                  getattr(parent, "_bot_env", {}) or {})
            self._bot_host_bridge = getattr(_tls, "host_bridge", None) or getattr(
                parent, "_bot_host_bridge", None
            )
            self._bot_sink = getattr(_tls, "sink", None) or getattr(parent, "_bot_sink", None)
        except Exception:
            self._bot_id = None

    tagged_init.__wrapped__ = original_init
    threading.Thread.__init__ = tagged_init
    _thread_hook_installed = True


def _untagged_thread(**kwargs):
    """A helper thread that must never be counted (or killed) as part of a bot."""
    thread = threading.Thread(**kwargs)
    thread._bot_id = None
    return thread


def _live_idents(bot_id, exclude_ident=None):
    """Idents of every still-running thread of ``bot_id``: its run threads plus spawned children."""
    idents = set()
    with _lock:
        for entry in _bots.get(bot_id, ()):
            if entry.get("alive"):
                idents.add(entry["thread_id"])
    dummy = getattr(threading, "_DummyThread", ())
    for thread in threading.enumerate():
        # Run threads are Java-created (dummy) threads whose liveness is tracked by their entry.
        if isinstance(thread, dummy) or getattr(thread, "_bot_id", None) != bot_id:
            continue
        try:
            if thread.is_alive() and thread.ident is not None:
                idents.add(thread.ident)
        except Exception:
            pass
    if exclude_ident is not None:
        idents.discard(exclude_ident)
    return idents


def _wait_until_gone(bot_id, timeout, exclude_ident=None):
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if not _live_idents(bot_id, exclude_ident):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _force_exit_all(bot_id, exclude_ident=None):
    """Injects SystemExit into every remaining thread of the bot; returns the injected count."""
    idents = _live_idents(bot_id, exclude_ident)
    for ident in idents:
        _inject_async_exit(ident)
    return len(idents)


def _bot_sink(bot_id):
    with _lock:
        for entry in _bots.get(bot_id, ()):
            if entry.get("sink") is not None:
                return entry["sink"]
    return None


def _warn(bot_id, sink, text):
    sink = sink or _bot_sink(bot_id)
    if sink is not None:
        try:
            sink.log("WARN", text)
            return
        except Exception:
            pass
    try:
        sys.stderr.write("[WARN] %s\n" % text)
    except Exception:
        pass


def _shutdown_bot(bot_id, delay, sink, exclude_ident=None):
    """Graceful wait, then SystemExit into all leftovers, then verify. True when all are gone."""
    if _wait_until_gone(bot_id, delay, exclude_ident):
        return True
    forced = _force_exit_all(bot_id, exclude_ident)
    _warn(bot_id, sink, "Stop timeout elapsed; forced %d thread(s) of this bot to exit." % forced)
    if _wait_until_gone(bot_id, FORCE_EXIT_VERIFY_SEC, exclude_ident):
        return True
    _warn(
        bot_id,
        sink,
        "%d thread(s) of this bot survived forced exit (likely blocked in native code); "
        "they will die when the blocking call returns." % len(_live_idents(bot_id, exclude_ident)),
    )
    return False


def _stop_delay():
    try:
        return float(os.getenv("BOT_HARD_STOP_DELAY", HARD_STOP_DELAY_SEC))
    except Exception:
        return HARD_STOP_DELAY_SEC


def _safe_stop(bot_object, sink):
    if sink is not None:
        _tls.sink = sink
    try:
        bot_object.stop()
    except Exception:
        _log("WARN", "Registered bot.stop() raised: %s" % traceback.format_exc())


def _inject_async_exit(thread_id):
    try:
        import ctypes

        result = ctypes.pythonapi.PyThreadState_SetAsyncExc(
            ctypes.c_ulong(thread_id), ctypes.py_object(SystemExit)
        )
        if result > 1:
            # Something went wrong: reset the exception state.
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(thread_id), None)
    except Exception:
        pass


def _log_entry(entry, level, text):
    sink = entry.get("sink")
    if sink is not None:
        try:
            sink.log(str(level), str(text))
            return
        except Exception:
            pass


def live_thread_count(bot_id):
    """Number of still-running threads (run thread + children) that belong to ``bot_id``."""
    return len(_live_idents(bot_id))


def stop_bot(bot_id):
    """Signals the bot to stop; forces every thread it owns out if it ignores the cooperative stop."""
    with _lock:
        entries = list(_bots.get(bot_id, ()))
    cooperative = builtins._BOT_STOP_EVENTS.get(bot_id)
    if not entries and not _live_idents(bot_id, threading.get_ident()):
        return False
    # 1. Cooperative signal first.
    if cooperative is not None:
        cooperative.set()
    for entry in entries:
        entry["event"].set()
    for entry in entries:
        bot_object = entry.get("obj")
        if bot_object is not None and hasattr(bot_object, "stop"):
            _untagged_thread(
                target=_safe_stop, args=(bot_object, entry.get("sink")), daemon=True
            ).start()
    # 2./3. Graceful wait, then SystemExit into all remaining threads, then verify.
    sink = entries[0].get("sink") if entries else None
    delay = _stop_delay()
    if delay > 0:
        _untagged_thread(
            target=_shutdown_bot,
            args=(bot_id, delay, sink, None),
            name="bot-stop-%s" % bot_id,
            daemon=True,
        ).start()
    return True


def run_bot(bot_id, script_path, env_json, work_dir_arg, data_dir_arg, extra_dir, sink,
            script_source=None, host_bridge=None):
    """Runs a user script. Called from Kotlin on a background thread; blocks until it returns."""
    env = _bot_environment(bot_id, env_json, work_dir_arg, data_dir_arg, extra_dir)
    _install_thread_hook()
    current = threading.current_thread()
    entry, stop_event = _register_bot_run(bot_id, sink)
    entry["dirs"] = [path for path in (extra_dir, work_dir_arg) if path]
    previous = _enter_bot_context(current, bot_id, env, sink, stop_event, entry, host_bridge,
                                  extra_dir, work_dir_arg)
    me = threading.get_ident()
    try:
        _execute_bot_source(script_path, script_source, stop_event)
        # A normal interpreter stays alive until its non-daemon threads finish; do the same instead
        # of reporting the bot as finished while its worker threads keep running.
        _wait_for_children(bot_id, stop_event, me)
        if not stop_event.is_set():
            _log("WARN", "Script finished; no long-running loop kept the bot alive.")
    finally:
        try:
            _reap_leftovers(bot_id, stop_event, sink, me)
        finally:
            _leave_bot_context(bot_id, current, entry, stop_event, previous)


def _nondaemon_children(bot_id, exclude_ident):
    dummy = getattr(threading, "_DummyThread", ())
    children = []
    for thread in threading.enumerate():
        if isinstance(thread, dummy) or getattr(thread, "_bot_id", None) != bot_id:
            continue
        try:
            if thread.daemon or thread.ident == exclude_ident or not thread.is_alive():
                continue
        except Exception:
            continue
        children.append(thread)
    return children


def _wait_for_children(bot_id, stop_event, me):
    """Blocks until the bot's non-daemon threads are done (or a stop is requested)."""
    announced = False
    while not stop_event.is_set():
        children = _nondaemon_children(bot_id, me)
        if not children:
            return
        if not announced:
            _log("INFO", "Main script finished; waiting for %d non-daemon thread(s)." % len(children))
            announced = True
        children[0].join(0.2)


def _reap_leftovers(bot_id, stop_event, sink, me):
    """Ends every thread the bot left behind so a finished run never leaves orphans running."""
    if not _live_idents(bot_id, me):
        return
    stop_event.set()
    _shutdown_bot(bot_id, min(_stop_delay(), 1.0), sink, me)


def _forget_bot_imports(dirs):
    """Drops helper modules and sys.path entries that belong to a finished bot's own directories."""
    roots = []
    for path in dirs:
        try:
            roots.append(os.path.realpath(path) + os.sep)
        except Exception:
            pass
    if not roots:
        return
    for name, module in list(sys.modules.items()):
        try:
            module_file = getattr(module, "__file__", None)
            if not module_file:
                continue
            real = os.path.realpath(module_file)
        except Exception:
            continue
        if any(real.startswith(root) for root in roots):
            sys.modules.pop(name, None)
    for path in dirs:
        while path in sys.path:
            sys.path.remove(path)


def _bot_environment(bot_id, env_json, work_dir, data_dir, extra_dir):
    try:
        env = json.loads(env_json) if env_json else {}
    except Exception:
        env = {}
    if not isinstance(env, dict):
        env = {}
    env["BOT_ID"] = bot_id
    env["BOT_WORK_DIR"] = work_dir or env.get("BOT_WORK_DIR", "")
    env["BOT_DATA_DIR"] = data_dir or env.get("BOT_DATA_DIR", "")
    env["BOT_EXTRA_DIR"] = extra_dir or env.get("BOT_EXTRA_DIR", "")
    return env


def _register_bot_run(bot_id, sink):
    me = threading.get_ident()
    stop_event = threading.Event()
    entry = {
        "event": stop_event,
        "obj": None,
        "sink": sink,
        "thread_id": me,
        "alive": True,
    }
    with _start_lock:
        if _live_idents(bot_id, me):
            _stop_previous_run(bot_id, sink, me)
        builtins._BOT_STOP_EVENTS[bot_id] = stop_event
        with _lock:
            _bots.setdefault(bot_id, []).append(entry)
    return entry, stop_event


def _stop_previous_run(bot_id, sink, thread_id):
    _warn(bot_id, sink, "Previous instance still running; stopping it before restart.")
    old_event = builtins._BOT_STOP_EVENTS.get(bot_id)
    if old_event is not None:
        old_event.set()
    with _lock:
        previous_entries = list(_bots.get(bot_id, ()))
    for old in previous_entries:
        old["event"].set()
        old_obj = old.get("obj")
        if old_obj is not None and hasattr(old_obj, "stop"):
            _untagged_thread(target=_safe_stop, args=(old_obj, old.get("sink")), daemon=True).start()
    if not _shutdown_bot(bot_id, _stop_delay(), sink, thread_id):
        raise RuntimeError("Refusing to start bot %s: a previous instance is still running." % bot_id)


def _enter_bot_context(current, bot_id, env, sink, stop_event, entry, host_bridge, extra_dir, work_dir):
    previous = {
        "thread_tag": getattr(current, "_bot_id", None),
        "env_overlay": getattr(_tls, "env_overlay", None),
        "sink": getattr(_tls, "sink", None),
        "stop_event": getattr(_tls, "stop_event", None),
        "bot_id": getattr(_tls, "bot_id", None),
        "entry": getattr(_tls, "entry", None),
        "host_bridge": getattr(_tls, "host_bridge", None),
    }
    current._bot_id = bot_id
    _tls.env_overlay = dict(env)
    _tls.sink = sink
    _tls.stop_event = stop_event
    _tls.bot_id = bot_id
    _tls.entry = entry
    _tls.host_bridge = host_bridge
    current._bot_env = dict(env)
    current._bot_host_bridge = host_bridge
    _install_proxy()
    _install_io()
    for extra_path in (extra_dir, work_dir):
        if extra_path and extra_path not in sys.path:
            sys.path.insert(0, extra_path)
    return previous


def _execute_bot_source(script_path, script_source, stop_event):
    try:
        _log("INFO", "Python engine started (thread %s)." % threading.current_thread().name)
        if script_source is None:
            with open(script_path, "r", encoding="utf-8") as handle:
                source = handle.read()
        else:
            source = script_source
        globals_dict = {
            "__name__": "__main__",
            "__file__": script_path,
            "__package__": None,
            "__builtins__": __builtins__,
        }
        try:
            exec(compile(source, script_path, "exec"), globals_dict)
        finally:
            globals_dict.pop("__builtins__", None)
    except SystemExit:
        _log("INFO", "Script stopped (SystemExit).")
        raise
    except BaseException as exc:
        _log("ERROR", traceback.format_exc())
        hint = missing_module_hint(exc)
        if hint:
            _log("ERROR", hint)
        raise


def missing_module_hint(exc):
    """Plain-language explanation for a missing import, or None for any other error."""
    if not isinstance(exc, ModuleNotFoundError):
        return None
    name = (getattr(exc, "name", None) or "").split(".")[0]
    if not name:
        return None
    return (
        "Module '%s' is not available: bots run on the app's built-in Python, which has only the "
        "standard library and the modules bundled with the app (pip packages cannot be installed). "
        "Use bot_runtime.http_request / bot_runtime.telegram, or put a pure-Python file next to the script "
        "as a helper module." % name
    )


def _leave_bot_context(bot_id, current, entry, stop_event, previous):
    entry["alive"] = False
    # The run thread is pooled by Kotlin: never leave it tagged for the next bot.
    try:
        current._bot_id = previous["thread_tag"]
        current._bot_env = {}
        current._bot_host_bridge = None
        current._bot_sink = None
    except Exception:
        pass
    # sys.path / sys.modules entries of this bot's own directories are dropped below, once no
    # other run of the same bot is alive.
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    _tls.env_overlay = previous["env_overlay"]
    _tls.sink = previous["sink"]
    _tls.stop_event = previous["stop_event"]
    _tls.bot_id = previous["bot_id"]
    _tls.entry = previous["entry"]
    _tls.host_bridge = previous["host_bridge"]
    with _lock:
        runs = _bots.get(bot_id)
        if runs is not None:
            try:
                runs.remove(entry)
            except ValueError:
                pass
            if not runs:
                _bots.pop(bot_id, None)
        still_running = bool(_bots.get(bot_id))
    if not still_running:
        _forget_bot_imports(entry.get("dirs") or ())
    # Do not remove a stop event installed by a newer run of this bot.
    if builtins._BOT_STOP_EVENTS.get(bot_id) is stop_event and not _live_idents(bot_id):
        builtins._BOT_STOP_EVENTS.pop(bot_id, None)

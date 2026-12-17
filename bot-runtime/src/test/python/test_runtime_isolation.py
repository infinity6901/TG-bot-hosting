"""Regression tests: thread env/log inheritance, orphan threads, disk quota, os.environ mapping."""
import collections.abc
import os
import sys
import tempfile
import textwrap
import threading
import time
import unittest

sys.path.insert(
    0,
    os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "src", "main", "python")
    ),
)
os.environ["BOT_HARD_STOP_DELAY"] = "0.3"

import bot_host  # noqa: E402


class Sink(object):
    def __init__(self):
        self.lines = []

    def log(self, level, text):
        self.lines.append((level, text))


def run(bot_id, source, env=None, data_dir=""):
    """Runs a script to completion on a helper thread; returns (sink, error-or-None)."""
    fd, path = tempfile.mkstemp(suffix=".py")
    with os.fdopen(fd, "w") as handle:
        handle.write(textwrap.dedent(source))
    sink = Sink()
    result = {}

    def target():
        import json
        try:
            bot_host.run_bot(bot_id, path, json.dumps(env or {}), "", data_dir, "", sink)
        except BaseException as exc:  # noqa
            result["err"] = exc

    thread = threading.Thread(target=target)
    thread._bot_id = None
    thread.start()
    thread.join(20)
    assert not thread.is_alive(), "run_bot did not return"
    return sink, result.get("err")


class ChildThreadInheritanceTest(unittest.TestCase):
    def test_child_thread_sees_bot_env_and_logs_to_bot_sink(self):
        sink, err = run("inherit", """
            import os, threading
            seen = {}
            def worker():
                seen["key"] = os.getenv("MYKEY")
                seen["id"] = os.environ.get("BOT_ID")
                print("child-line")
            t = threading.Thread(target=worker)
            t.start()
            t.join()
            assert seen == {"key": "secret", "id": "inherit"}, seen
        """, env={"MYKEY": "secret"})
        self.assertIsNone(err)
        self.assertIn(("STDOUT", "child-line"), sink.lines)


class OrphanThreadTest(unittest.TestCase):
    def test_run_waits_for_non_daemon_threads(self):
        marker = tempfile.mktemp()
        sink, err = run("nondaemon", """
            import threading, time
            def worker():
                time.sleep(0.6)
                open(%r, "w").write("done")
            threading.Thread(target=worker).start()
        """ % marker)
        self.assertIsNone(err)
        self.assertTrue(os.path.exists(marker), "run_bot returned before the worker finished")

    def test_daemon_threads_are_stopped_when_script_returns(self):
        sink, err = run("daemon", """
            import threading, time
            def worker():
                while True:
                    time.sleep(0.02)
            threading.Thread(target=worker, daemon=True).start()
        """)
        self.assertIsNone(err)
        deadline = time.time() + 5
        while time.time() < deadline and bot_host._live_idents("daemon"):
            time.sleep(0.05)
        self.assertFalse(bot_host._live_idents("daemon"))


class QuotaTest(unittest.TestCase):
    def test_rewriting_one_file_does_not_accumulate(self):
        data = tempfile.mkdtemp()
        sink, err = run("quota-rewrite", """
            import bot_runtime
            for _ in range(40):
                bot_runtime.write_data("state.json", "x" * 1024 * 1024)
        """, data_dir=data)
        self.assertIsNone(err, sink.lines)

    def test_total_size_over_budget_is_rejected(self):
        data = tempfile.mkdtemp()
        sink, err = run("quota-total", """
            import bot_runtime
            wrote = 0
            try:
                for i in range(40):
                    bot_runtime.write_data("f%d.bin" % i, b"x" * 1024 * 1024)
                    wrote += 1
            except OSError:
                pass
            assert wrote == 32, wrote
        """, data_dir=data)
        self.assertIsNone(err, sink.lines)

    def test_http_body_over_limit_is_rejected_before_binder(self):
        sink, err = run("httpcap", """
            import bot_runtime
            try:
                bot_runtime.http_request("POST", "https://api.telegram.org/x", body=b"x" * (200 * 1024))
            except ValueError:
                pass
            else:
                raise AssertionError("oversized body accepted")
        """)
        self.assertIsNone(err, sink.lines)


class EnvProxyTest(unittest.TestCase):
    def test_environ_proxy_is_a_real_mutable_mapping(self):
        bot_host._install_proxy()
        self.assertIsInstance(os.environ, collections.abc.MutableMapping)
        merged = os.environ | {"EXTRA_KEY": "1"}
        self.assertEqual("1", merged["EXTRA_KEY"])


if __name__ == "__main__":
    unittest.main()

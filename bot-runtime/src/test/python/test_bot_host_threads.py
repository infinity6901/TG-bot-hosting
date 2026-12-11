"""Local tests for bot_host thread tracking in the Python runtime companion."""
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
        os.path.join(
            os.path.dirname(__file__), "..", "..", "..",
            "src", "main", "python"
        )
    ),
)
os.environ["BOT_HARD_STOP_DELAY"] = "0.3"
import builtins

import bot_host  # noqa: E402


class Sink(object):
    def __init__(self):
        self.lines = []

    def log(self, level, text):
        self.lines.append((level, text))


def write(src):
    f = tempfile.NamedTemporaryFile("w", suffix=".py", delete=False)
    f.write(textwrap.dedent(src))
    f.close()
    return f.name


def start(bot_id, path, sink=None):
    sink = sink or Sink()
    result = {}

    def target():
        try:
            bot_host.run_bot(bot_id, path, "{}", "", "", "", sink)
        except BaseException as e:  # noqa
            result["err"] = e

    t = threading.Thread(target=target)
    t._bot_id = None
    t.start()
    return t, sink, result


def wait_for(cond, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


UNCOOPERATIVE = """
    import threading, time
    def worker():
        while True:
            time.sleep(0.02)
    for _ in range(3):
        threading.Thread(target=worker, daemon=True).start()
    while True:
        time.sleep(0.02)
"""

COOPERATIVE = """
    import threading, builtins
    ev = builtins._BOT_STOP_EVENTS["coop"]
    def worker():
        ev.wait()
    threading.Thread(target=worker).start()
    ev.wait()
"""


class BotHostThreadTest(unittest.TestCase):
    def tearDown(self):
        for bid in list(bot_host._bots):
            bot_host.stop_bot(bid)
        wait_for(lambda: not bot_host._bots)

    def test_children_are_tagged_and_killed(self):
        t, sink, _ = start("b1", write(UNCOOPERATIVE))
        self.assertTrue(wait_for(lambda: len(bot_host._live_idents("b1")) == 4))
        self.assertTrue(bot_host.stop_bot("b1"))
        self.assertTrue(wait_for(lambda: not bot_host._live_idents("b1")))
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertTrue(any("forced" in x[1] for x in sink.lines))

    def test_cooperative_event_stops_without_force(self):
        t, sink, _ = start("coop", write(COOPERATIVE))
        self.assertTrue(wait_for(lambda: len(bot_host._live_idents("coop")) == 2))
        bot_host.stop_bot("coop")
        self.assertTrue(wait_for(lambda: not bot_host._live_idents("coop")))
        t.join(3)
        self.assertFalse(any("forced" in x[1] for x in sink.lines))

    def test_live_thread_count_reaches_zero_after_stop(self):
        t, _, _ = start("cnt", write(UNCOOPERATIVE))
        self.assertTrue(wait_for(lambda: bot_host.live_thread_count("cnt") == 4))
        bot_host.stop_bot("cnt")
        self.assertTrue(wait_for(lambda: bot_host.live_thread_count("cnt") == 0))

    def test_other_bots_untouched(self):
        t1, _, _ = start("a", write(UNCOOPERATIVE))
        t2, _, _ = start("b", write(UNCOOPERATIVE))
        self.assertTrue(wait_for(lambda: len(bot_host._live_idents("a")) == 4 and len(bot_host._live_idents("b")) == 4))
        bot_host.stop_bot("a")
        self.assertTrue(wait_for(lambda: not bot_host._live_idents("a")))
        self.assertEqual(4, len(bot_host._live_idents("b")))

    def test_restart_never_overlaps(self):
        path = write(UNCOOPERATIVE)
        t1, _, _ = start("r", path)
        self.assertTrue(wait_for(lambda: len(bot_host._live_idents("r")) == 4))
        old = [t for t in threading.enumerate() if getattr(t, "_bot_id", None) == "r"]
        self.assertEqual(4, len(old))
        t2, sink2, res = start("r", path)  # no stop in between
        self.assertTrue(wait_for(lambda: not any(t.is_alive() for t in old)))
        self.assertTrue(wait_for(lambda: len(bot_host._live_idents("r")) == 4))
        self.assertNotIn("err", res)
        self.assertTrue(any("Previous instance" in x[1] for x in sink2.lines))

    def test_run_thread_tag_is_reset(self):
        path = write("x = 1\n")
        seen = {}

        def target():
            bot_host.run_bot("tag", path, "{}", "", "", "", Sink())
            seen["tag"] = getattr(threading.current_thread(), "_bot_id", "missing")

        t = threading.Thread(target=target)
        t.start()
        t.join(3)
        self.assertIsNone(seen["tag"])
        self.assertNotIn("tag", builtins._BOT_STOP_EVENTS)


if __name__ == "__main__":
    unittest.main()

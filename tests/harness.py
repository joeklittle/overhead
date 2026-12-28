"""A very small test runner: runs tests side by side and prints one line each."""
import json
import os
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

TESTS = []
_note = threading.local()


def test(f):
    TESTS.append(f)
    return f


def check(ok, note):
    _note.text = note
    if not ok:
        raise AssertionError(note)


def _one(f):
    _note.text = ""
    t = time.time()
    try:
        f()
        return f.__name__, True, _note.text, time.time() - t
    except AssertionError as e:
        return f.__name__, False, str(e), time.time() - t
    except Exception:
        return f.__name__, False, traceback.format_exc(limit=4), time.time() - t


def run(words=(), workers=4, save=None):
    workers = int(os.environ.get("OVERHEAD_TEST_WORKERS", workers))  # fewer at a time on a PC that is busy or short of memory
    todo = [f for f in TESTS if not words or any(w in f.__name__ for w in words)]
    bad, results = 0, []
    with ThreadPoolExecutor(workers) as ex:
        for name, ok, note, took in ex.map(_one, todo):
            bad += not ok
            results.append({"test": name, "ok": ok, "note": note, "seconds": round(took, 1)})
            print("%s  %-46s %s" % ("ok  " if ok else "FAIL", name.replace("_", " "), note), flush=True)
    print("%d of %d passed" % (len(todo) - bad, len(todo)))
    if save:
        with open(save, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1)
    return 1 if bad else 0

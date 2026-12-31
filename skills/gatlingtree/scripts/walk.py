#!/usr/bin/env python3
"""Walk the tree: ask every question, keep every answer, and never wait for one.

    python3 walk.py REVIEW_FOLDER [--only PATH ...] [--steps N]

The walk goes down the tree a piece at a time. The engine reads a piece, every question that hangs from it is sent, and
the walk moves on. Answers come in while later pieces are being read. The only thing it ever waits for is a free slot.

Each answer is saved to answers.jsonl the moment it arrives, so you can stop at any time: press Ctrl-C, or make a file
called STOP in the review folder. Run the same command to carry on. It reads its way back to the first unanswered
question, which costs one prompt, and continues from there.

An answer belongs to its exact prompt. Change the code or a question, run tree.py again, and the next walk asks only what
changed.

    --only orders src/api    walk just these areas, folders or files
    --steps 10               stop after ten steps, to try things out
    --thinking               also save the model's thinking, which is long

It ends with 0 if everything was answered, 1 if some questions got no usable answer, 2 if the engine was the problem, and
75 if it was stopped.
"""
import argparse
import collections
import json
import os
import re
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from engine import Engine, Rejected, Unreachable
from review import Review, fail, json_objects, open_many_files, plural, seal
from tree import matches

VERDICTS = ("issue", "clean", "unsure")
DONE, INCOMPLETE, ENGINE, STOPPED = 0, 1, 2, 75


def say(text):
    print(time.strftime("%H:%M:%S ") + text, flush=True)


def read_answer(reply):
    """-> (the answer, None), or (None, what was wrong with it)"""
    for found in json_objects(reply.text):
        if found.get("verdict") in VERDICTS:
            return found, None
    return None, "cut off at the token limit" if reply.finish == "length" else "no readable answer"


class Walk:
    def __init__(self, review, engine, only=(), steps=None, tries=3, every=60, patience=1800, thinking=False):
        self.review, self.engine = review, engine
        self.only, self.steps, self.tries = only, steps, tries
        self.every, self.patience, self.thinking = every, patience, thinking
        self.free = threading.Semaphore(engine.slots)
        self.pool = ThreadPoolExecutor(engine.slots)
        self.lock, self.over = threading.Lock(), threading.Event()         # the lock guards the file and the counters below
        self.how = seal(str(engine.max_tokens), json.dumps(engine.question_request, sort_keys=True))
        self.done, self.cut = set(), set()                                 # answered, and ran out of room when asked just like this
        for r in review.journal():
            if "answer" in r:
                self.done.add(r["key"])
            elif r.get("cut") == self.how:
                self.cut.add(r["failed"])
        self.tried, self.scope = collections.Counter(), None
        self.running, self.live = 0, {}                                    # requests in progress, and their tokens so far
        self.answered = self.made = self.sent = self.reused = self.reread = 0
        self.best, self.watcher = None, None
        self.recent = collections.deque(maxlen=50)                         # did the last questions find their prompt cached?
        self.ends, self.sending = collections.deque(maxlen=50), False       # did the last answers run out of room?
        self.rejected, self.trouble, self.fatal, self.lost, self.grumbled = 0, None, None, 0, 0.0
        self.total = self.left = self.gone = self.short = self.step = self.last_step = 0      # gone: won't be asked again. short: because they ran out of room
        self.where, self.began, self.busy = "", time.time(), collections.deque(maxlen=60)
        path = review.path(review.record)
        torn = False
        if path.exists() and path.stat().st_size:
            with open(path, "rb") as f:
                torn = f.read()[-1:] != b"\n"
        self.file = open(path, "a")
        try:                                                               # two walks at once would ask everything twice
            import fcntl
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.pool.shutdown()
            self.file.close()
            fail("another walk is already running in this folder.")
        except (ImportError, OSError):
            pass                                                           # not every system can lock a file
        if torn:
            self.file.write("\n")

    # ------------------------------------------------------------ what is left to ask

    def wanted(self, node):
        return not self.only or any(p in node.areas or node.file == p or node.file.startswith(p.rstrip("/") + "/") or matches(node.file, p) for p in self.only)

    def plan(self):
        """-> {node: its unanswered questions}, how many lie at or below each node, and how many of its branches have any"""
        todo, below, forks, steps, first = {}, collections.Counter(), collections.Counter(), set(), self.scope is None
        read = sent = 0
        self.total = self.gone = self.short = 0
        for node in self.review.nodes():
            if not node.questions or not self.wanted(node) or not first and node.step not in self.scope:
                continue
            missing = [q for q in node.questions if self.review.key(node, q) not in self.done and self.due(node, q)]
            whole = [q for q in missing if self.review.key(node, q) not in self.cut]
            open_ = [q for q in whole if self.tried[self.review.key(node, q)] < self.tries]
            if open_ and node.step not in steps:
                if self.steps and len(steps) == self.steps:
                    break
                steps.add(node.step)
            if first and self.steps and node.step not in steps:              # answered on an earlier day, so not part of this stretch
                continue
            self.total += len(missing) + sum(self.review.key(node, q) in self.done for q in node.questions)
            self.gone += len(missing) - len(open_)
            self.short += len(missing) - len(whole)
            if not open_:
                continue
            todo[node.id] = open_
            read += sum(len(q["ask"]) for q in open_)
            sent += sum(len(q["ask"]) + node.length for q in open_)
            up = node
            while up is not None:
                read += 0 if below[up.id] else len(up.text)
                if not below[up.id] and up.parent is not None:
                    forks[up.parent.id] += 1
                below[up.id] += len(open_)
                up = up.parent
        if first:
            self.scope = steps if self.steps else None                      # a short stretch stays the same stretch
            self.best = 1 - read / sent if sent else None                    # the most of the prompt text that can be reused, if every piece is read once
        self.left, self.last_step, self.step = sum(len(v) for v in todo.values()), len(steps), 0
        return todo, below, forks

    def due(self, node, question):
        """Is it time to ask this one? The second tree holds some questions back."""
        return True

    # ------------------------------------------------------------ the walk

    def go(self, todo, below, forks):
        at = None
        for node in self.review.nodes():
            if not below[node.id]:
                continue
            if node.step is not None and node.step != at:
                at, self.step = node.step, self.step + 1
            self.where = node.name
            questions = todo.get(node.id, ())
            node.returns = forks[node.id] > 1                              # the walk will come back to this one
            if questions or node.returns:
                self.load(node)
            for question in questions:
                if node.stale:
                    self.load(node)
                self.free.acquire()                                        # the only wait in the whole walk
                if self.trouble or self.fatal:
                    self.free.release()
                    return
                with self.lock:
                    self.running += 1
                self.pool.submit(self.ask, node, question)
            if self.trouble or self.fatal:
                return

    def load(self, node):
        """Have the engine read everything down to this node and keep it. Only the new text costs anything."""
        up = node.parent
        if up is not None and up.stale and up.returns and self.lost < 3:       # more branches will need it, so read it once more
            self.load(up)
        for _ in range(1 + self.engine.pair):
            self.free.acquire()
        try:
            began, reply = time.time(), self.send(node.pieces, load=True)
        except Unreachable as e:
            self.trouble = self.trouble or str(e)
            return
        except Rejected as e:
            self.fatal = "The engine rejected a load. " + str(e)
            return
        except Exception as e:
            self.fatal = "The engine load failed. %s: %s" % (type(e).__name__, e)
            return
        finally:
            for _ in range(1 + self.engine.pair):
                self.free.release()
        node.stale, node.tokens = False, reply.size
        self.note({"load": node.name, "at": round(began, 1), "secs": round(reply.secs, 2), "size": reply.size, "prompt": reply.prompt, "cached": reply.cached})
        if reply.cached is not None:
            with self.lock:
                self.sent += reply.prompt
                self.reused += reply.cached
        if up is not None and up.tokens and reply.cached is not None:
            kept = getattr(reply, "before", reply.cached) >= .9 * up.tokens
            up.stale = not kept
            self.lost = 0 if kept else self.lost + 1                       # if reading again keeps not helping, stop doing it

    def ask(self, node, question):
        key, began = self.review.key(node, question), time.time()
        ident = threading.get_ident()

        def token():
            self.live[ident] = self.live.get(ident, 0) + 1
        try:
            reply, answer, wrong = self.put(node, question, self.engine.max_tokens, token)
            self.count(node, reply)
            self.ends.append(answer is None and reply.finish == "length")
            if answer is None:
                if self.ends[-1]:                                          # it won't get shorter by asking again. The second tree settles it
                    self.cut.add(key)
                self.miss(key, question, wrong, reply)
                if self.sending and sum(self.ends) > 25:
                    self.fatal = "Half of the answers are running out of room. Raise max_tokens in review.jsonc."
                return
            record = dict(question, key=key, step=node.name, answer=answer, model=self.engine.model, at=round(began, 1), secs=round(reply.secs, 1),
                          prompt=reply.prompt, cached=reply.cached, made=reply.made, **getattr(reply, "more", {}))
            if self.thinking:
                record["thinking"] = reply.thinking
            if self.note(record):
                with self.lock:
                    self.done.add(key)
                    self.answered += 1
                    self.left -= 1
                    self.rejected = 0
        except Unreachable as e:
            self.miss(key, question, str(e))
            self.trouble = self.trouble or str(e)
        except Rejected as e:
            self.miss(key, question, str(e))
            self.rejected += 1
            if self.rejected >= 5:                                         # not one odd prompt, but something about all of them
                self.fatal = "The engine keeps rejecting requests. " + str(e)
        except Exception as e:                                             # never lose a slot to a surprise
            self.miss(key, question, "%s: %s" % (type(e).__name__, e))
        finally:
            self.live.pop(ident, None)
            with self.lock:
                self.running -= 1
            self.free.release()

    def put(self, node, question, limit, on_token):
        """Ask one question. -> the reply, the answer in it or None, and what was wrong if there is none"""
        reply = self.send(node.pieces, question["ask"], limit, on_token)
        return (reply,) + read_answer(reply)

    def send(self, pieces, question=None, limit=1, on_token=None, load=False, **more):
        """A short hiccup is waited out here. A longer one stops the walk until the engine is back."""
        for pause in (2, 5, 15, None):
            try:
                return self.engine.load(pieces) if load else self.engine.send(pieces, question, limit, on_token, **more)
            except Unreachable as e:
                if pause is None or self.trouble:
                    raise
                if time.time() - self.grumbled > 60:                         # once a minute is enough
                    self.grumbled = time.time()
                    say("No answer (%s). Trying again." % str(e)[:160])
                time.sleep(pause)

    # ------------------------------------------------------------ keeping count

    def note(self, record):
        """Save one line. -> whether it worked"""
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self.lock:
            try:
                self.file.write(line)
                self.file.flush()
                return True
            except OSError as e:                                           # a full disk, most likely. Asking more would be wasted
                self.fatal = "Can't save to %s: %s" % (self.review.record, e)
                return False

    def miss(self, key, question, why, reply=None):
        self.tried[key] += 1
        record = {"failed": key, "file": question["file"], "about": question["about"], "kind": question["kind"], "why": why[:500], "at": round(time.time(), 1)}
        if reply is not None:
            record.update(prompt=reply.prompt, cached=reply.cached, made=reply.made, tail=(reply.text or reply.thinking)[-300:])
            if key in self.cut:
                record["cut"] = self.how
        self.note(record)

    def count(self, node, reply):
        with self.lock:
            self.made += reply.made or 0
            if reply.cached is None or not reply.prompt:
                return
            self.sent += reply.prompt
            self.reused += reply.cached
            size, found = getattr(reply, "opening", (reply.prompt, reply.cached))       # in a conversation, only the first request counts
            kept = found >= .9 * (node.tokens or size)
            self.recent.append(kept)
            if not kept:
                node.stale = True
                self.reread += size - found
            if len(self.recent) == 50 and sum(self.recent) < 10:
                self.fatal = "The engine isn't reusing the shared prompts, so it spends its time re-reading them. Run engine.py to see what works."

    def status(self):
        now = time.time()
        busy = sum(self.busy) / max(1, len(self.busy))
        rate = (self.made + sum(list(self.live.values()))) / max(1, now - self.began)
        eta = self.left * (now - self.began) / self.answered if self.answered >= 2 * self.engine.slots else None
        return {"step": self.step, "steps": self.last_step, "where": self.where, "answered": self.total - self.left - self.gone, "questions": self.total,
                "failed": self.failed(), "busy": round(busy, 1), "slots": self.engine.slots, "tokens_per_second": round(rate, 1),
                "reused": round(self.reused / self.sent, 4) if self.sent else None, "seconds_left": round(eta) if eta else None, "at": round(now)}

    def aside(self):
        """Anything else worth saying each time."""
        return ""

    def save_status(self, s):
        try:
            self.review.path("status.json").write_text(json.dumps(s, indent=1))
        except OSError:                                                    # the walk matters more than its status
            pass

    def failed(self):
        return sum(1 for k in list(self.tried) if k not in self.done)

    def watch(self):
        """Once a second, see how busy the engine is and whether to stop. Now and then, say how it is going."""
        spoke, stop = time.time(), self.review.path("STOP")
        while not self.over.wait(1):
            self.busy.append(min(self.running, self.engine.slots))
            if stop.exists():
                stop.unlink()
                self.stop()
            if time.time() - spoke >= self.every:
                spoke, s = time.time(), self.status()
                self.save_status(s)
                say("step {step:,} of {steps:,}   {answered:,} of {questions:,} answered   {busy:.0f} of {slots} busy   {tokens_per_second:,.0f} tok/s".format(**s)
                    + ("   {:.1%} reused{}".format(s["reused"], " of {:.1%} possible".format(self.best) if self.best else "") if s["reused"] is not None else "")
                    + ("   {} left".format(span(s["seconds_left"])) if s["seconds_left"] else "") + ("   {failed} failed".format(**s) if s["failed"] else "") + self.aside())

    def stop(self, *_):
        """Stop now. Finished answers are already saved; the ones in progress will be asked again."""
        if not self.lock.acquire(timeout=5):
            os._exit(STOPPED)
        self.file.write(json.dumps({"stop": round(time.time(), 1), "why": "stopped", "dropped": self.running}) + "\n")
        self.file.flush()
        os.fsync(self.file.fileno())
        say("Stopped, with %d answers in progress dropped. Run the same command to carry on." % self.running)
        os._exit(STOPPED)

    # ------------------------------------------------------------ start to finish

    def engine_is_back(self):
        """Wait for an engine that went away, checking every half minute."""
        say("The engine has stopped answering (%s). Waiting for it." % self.trouble[:160])
        until = time.time() + self.patience
        while time.time() < until:
            try:
                self.engine.send(["Be brief.\n"], "Say ready.", 16)
                say("It's back. Carrying on.")
                self.trouble = None
                return True
            except (Unreachable, Rejected):
                time.sleep(min(30, self.patience / 10))
        return False

    def more(self):
        return "Asking %s again that got no usable answer." % plural(self.left, "question")

    def run(self):
        try:
            return self._run()
        finally:
            self.close()

    def _run(self):
        signal.signal(signal.SIGINT, self.stop)
        signal.signal(signal.SIGTERM, self.stop)
        todo, below, forks = self.plan()
        say("{:,} questions to ask in {:,} steps, {:,} at once. {:,} are already answered.".format(self.left, self.last_step, self.engine.slots, self.total - self.left))
        self.note({"start": round(time.time(), 1), "commit": self.review.header().get("commit"), "model": self.engine.model, "slots": self.engine.slots, "questions": self.left})
        self.watcher = threading.Thread(target=self.watch, name="watch", daemon=True)
        self.watcher.start()
        while todo and not self.fatal:
            self.sending = True
            self.go(todo, below, forks)
            self.sending = False
            while self.running:                                            # the last few answers
                time.sleep(.05)
            if self.trouble and not self.fatal and not self.engine_is_back():
                self.fatal = "The engine didn't come back."
            todo, below, forks = self.plan()                                # anything that failed gets another try
            if todo and not self.fatal:
                say(self.more())
        self.over.set()
        self.watcher.join(10)                                               # if it were still printing as Python shuts down, Python would abort
        self.note({"stop": round(time.time(), 1), "why": self.fatal or "finished"})
        self.save_status(self.status())
        try:
            self.wrap_up()
        except OSError as e:
            self.fatal = self.fatal or "Can't save the results: %s" % e
        for line in summary(self.review):
            say(line)
        if self.fatal:
            say(self.fatal)
            return ENGINE
        if self.short:
            say("%s ran out of room before the answer. The second tree settles those. To ask them again instead, raise max_tokens in review.jsonc." % plural(self.short, "question"))
        if self.gone > self.short:
            say("%s still without a usable answer after %d tries. Run the same command to try again." % (plural(self.gone - self.short, "question"), self.tries))
        return INCOMPLETE if self.gone else DONE

    def close(self):
        """Release the watcher, worker pool, and journal after a run."""
        self.over.set()
        if self.watcher is not None:
            self.watcher.join(10)
        self.pool.shutdown()
        if not self.file.closed:
            try:
                self.file.close()
            except OSError as e:
                self.fatal = self.fatal or "Can't save to %s: %s" % (self.review.record, e)

    def wrap_up(self):
        """Something to do with the answers, once they are all in."""


def span(seconds):
    return "%.0f min" % (seconds / 60) if seconds < 5400 else "%.1f h" % (seconds / 3600)


def summary(review):
    """Totals over every sitting, from the journal, so a run that was stopped and restarted is counted whole."""
    sittings, t = [], collections.Counter()
    for r in review.journal():
        if "start" in r:
            sittings.append([r["start"], r["start"], r["slots"], 0.0])
        end = r.get("stop") or r.get("at", 0) + r.get("secs", 0)
        if not sittings or not end:
            continue
        sittings[-1][1] = max(sittings[-1][1], end)
        if "answer" in r or "load" in r or "failed" in r:
            t["sent"] += r.get("prompt") or 0
            t["cached"] += r.get("cached") or 0
            t["known"] += r.get("cached") is not None
            t["made"] += r.get("made") or 0
            t["lost"] += (r.get("made") or 0) if "cut" in r else 0
            t["answers"] += "answer" in r
            if "answer" in r:
                sittings[-1][3] += r["secs"]
    time_, room = sum(b - a for a, b, _, _ in sittings), sum((b - a) * n for a, b, n, _ in sittings)
    if not t["answers"] or not time_:
        return []
    out = ["Altogether: {:,} answers in {}, over {} sitting{}.".format(t["answers"], span(time_), len(sittings), "" if len(sittings) == 1 else "s"),
           "{:,.0f} tokens written, {:,.0f} a second. {:.0f}% of the slots were busy.".format(t["made"], t["made"] / time_, 100 * sum(s[3] for s in sittings) / room)]
    if t["lost"] > .02 * t["made"]:
        out.append("{:.0%} of that went into answers that ran out of room.".format(t["lost"] / t["made"]))
    if t["known"]:
        out.append("{:,.0f} prompt tokens sent, {:.1%} of them reused.".format(t["sent"], t["cached"] / max(1, t["sent"])))
    return out


def main():
    ap = options(__doc__)
    a = ap.parse_args()
    review = Review(a.folder)
    sys.exit(Walk(review, Engine(review.engine), a.only, a.steps, a.tries, a.every, a.patience * 60, a.thinking).run())


def options(words):
    """What every walk can be told."""
    open_many_files()
    ap = argparse.ArgumentParser(description=words, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--only", nargs="+", default=[], metavar="PATH")
    ap.add_argument("--steps", type=int)
    ap.add_argument("--tries", type=int, default=3)
    ap.add_argument("--every", type=float, default=60, metavar="SECONDS", help="how often to say how it is going")
    ap.add_argument("--patience", type=float, default=30, metavar="MINUTES", help="how long to wait for an engine that went away")
    ap.add_argument("--thinking", action="store_true")
    return ap


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Test whether an engine suits GatlingTree, before trusting a long run to it.

    python3 engine.py REVIEW_FOLDER [--tokens 20000] [--levels 1,8,32,64,128]
    python3 engine.py REVIEW_FOLDER --judge

It checks the things the walk depends on:

    Reuse        a second question on the same prompt reads only the question
    Growth       a prompt that gets longer reads only what was added (each ring does this)
    Fork         going back to the shorter prompt, then a different way, still reuses it (each step does this)
    Lasts        after one question has used a prompt, the next one still finds it (every question does this)
    At once      total output rises with the number of requests, and they all share one copy of the prompt

Engines save their place in a prompt at different points, so it tries two layouts and suggests the one that works:

    system       all the shared text is one system message, which gets longer
    turns        each piece is a turn in a conversation, which gets longer

With some models, an engine can only pick up a prompt at places it saved, and the first question to use a new place takes
it along. The next one has to read that piece again, so everything is read twice. A place lasts if two prompts part there.
So if that happens, it suggests "pair": each piece is loaded by two tiny requests at once, which part right after it.

With --judge it tests the second tree's engine, which also has to be able to call tools.

The engine needs an OpenAI-style chat API with streaming. Most can report how much of a prompt they reused, sometimes
only when asked: vLLM needs --enable-prompt-tokens-details, SGLang needs --enable-cache-report.
"""
import argparse
import functools
import http.client
import json
import os
import random
import sys
import threading
import time
import urllib.parse
import uuid

from review import Review, fail, open_many_files

print = functools.partial(print, flush=True)                                 # so that a log shows each line when it is written


LAYOUTS = ("system", "turns")


class Unreachable(Exception):
    """The engine is down, restarting or refusing work for now. Worth trying again."""


class Rejected(Exception):
    """The engine understood the request and said no. Trying again won't help."""


class Reply:
    text = thinking = ""
    calls = ()                       # the tools it asked for: [{"id", "name", "arguments"}]
    finish = prompt = cached = made = None
    first = secs = 0.0

    def carry_on(self, shown):
        """The messages that come after this reply in a conversation: what it said and asked for, then what each tool showed."""
        said, results = {"role": "assistant", "content": self.text[:8000] or ("" if self.calls else "(no answer)")}, []
        for call, words in zip(self.calls, shown):
            name = call["id"] or uuid.uuid4().hex[:9]
            try:
                good = isinstance(json.loads(call["arguments"]), dict)
            except ValueError:
                good = False                                             # engines reject the whole conversation over this
            said.setdefault("tool_calls", []).append({"id": name, "type": "function", "function": {"name": call["name"], "arguments": call["arguments"] if good else "{}"}})
            results.append({"role": "tool", "tool_call_id": name, "content": words})
        return [said] + results


class Engine:
    """One local engine, over its OpenAI-style chat API. Standard library only."""

    def __init__(self, settings):
        if not settings.get("url") or not settings.get("model"):
            fail('review.jsonc needs an "engine" with a "url" and a "model".')
        self.url = urllib.parse.urlparse(settings["url"].rstrip("/"))
        self.model = settings["model"]
        self.slots = int(settings.get("slots", 32))
        self.layout = settings.get("layout", "system")
        if self.layout not in LAYOUTS:
            fail('"layout" must be one of: %s.' % ", ".join(LAYOUTS))
        self.pair = bool(settings.get("pair", False)) and self.slots > 1
        self.max_tokens = int(settings.get("max_tokens", 30000))
        self.request = settings.get("request", {})
        self.question_request = settings.get("question_request", {})
        self.quiet = float(settings.get("quiet_minutes", 30)) * 60       # how long it may say nothing before we give up
        self.key = os.environ.get(settings.get("key_env", ""), "")
        if settings.get("key_file"):
            with open(os.path.expanduser(settings["key_file"])) as f:
                self.key = f.read().strip()

    def messages(self, pieces, question=None):
        """The chat messages for the pieces of a prompt, top first. Without a question, it is a request to load them."""
        if self.layout == "system":
            return [{"role": "system", "content": "".join(pieces)}, {"role": "user", "content": question or "Ready."}]
        chat = [{"role": "system", "content": pieces[0]}]
        for piece in pieces[1:]:
            chat += [{"role": "user", "content": piece}, {"role": "assistant", "content": "Noted."}]
        if question:
            return chat + [{"role": "user", "content": question}]
        return chat[:-1] if len(pieces) > 1 else chat + [{"role": "user", "content": "Ready."}]      # end on the piece itself

    def load(self, pieces):
        """Have the engine read the pieces and keep them. -> the reply, with the tokens of both requests if it took two, and
        the `size` of what is loaded"""
        if not self.pair:
            reply = self.send(pieces)
            reply.size = reply.prompt
            return reply
        got, wrong = [], []

        def one(words):
            try:
                got.append(self.send(pieces, words, load=True))
            except Exception as e:
                wrong.append(e)
        two = [threading.Thread(target=one, args=(words,)) for words in ("Ready?", "Set?")]
        [t.start() for t in two]
        [t.join() for t in two]
        if wrong:
            raise wrong[0]
        reply, other = sorted(got, key=lambda r: r.cached or 0)
        reply.size, reply.before = reply.prompt, reply.cached                    # what was cached before this load
        if reply.cached is not None and other.cached is not None:
            reply.prompt, reply.cached = reply.prompt + other.prompt, reply.cached + other.cached
        reply.secs = max(reply.secs, other.secs)
        return reply

    def send(self, pieces, question=None, max_tokens=1, on_token=None, turns=(), extra=None, load=False):
        """One request, streamed. Without a question it only makes the engine read the pieces. `turns` are the messages that
        followed the question, in a conversation with tools."""
        body = {"model": self.model, "max_tokens": max_tokens, "stream": True, "stream_options": {"include_usage": True},
                "messages": self.messages(pieces, question) + list(turns)}
        body.update(self.request)
        if question and not load:
            body.update(self.question_request)
        body.update(extra or {})
        headers = {"Content-Type": "application/json", "Connection": "close"}
        if self.key:
            headers["Authorization"] = "Bearer " + self.key
        kind = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
        link = kind(self.url.hostname, self.url.port, timeout=self.quiet)
        reply, start = Reply(), time.time()
        try:
            link.request("POST", self.url.path + "/chat/completions", json.dumps(body).encode(), headers)
            answer = link.getresponse()
            if answer.status != 200:
                words = answer.read(600).decode("utf-8", "replace")
                raise (Unreachable if answer.status in (408, 425, 429, 500, 502, 503, 504) else Rejected)("HTTP %d: %s" % (answer.status, words))
            self._read(answer, reply, start, on_token)
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise Unreachable("%s: %s" % (type(e).__name__, e))
        finally:
            link.close()
        reply.secs = time.time() - start
        return reply

    @staticmethod
    def _read(answer, reply, start, on_token):
        text, thinking, calls = [], [], {}
        for line in answer:
            if not line.startswith(b"data:"):
                continue
            line = line[5:].strip()
            if line == b"[DONE]":
                break
            event = json.loads(line)
            if event.get("error"):
                raise Unreachable(str(event["error"])[:600])
            usage = event.get("usage")
            if usage:
                reply.prompt, reply.made = usage.get("prompt_tokens"), usage.get("completion_tokens")
                reply.cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            if reply.cached is None and event.get("timings"):              # llama.cpp says it here
                reply.cached = event["timings"].get("cache_n")
            for choice in event.get("choices") or []:
                reply.finish = choice.get("finish_reason") or reply.finish
                delta = choice.get("delta") or {}
                a, b = delta.get("content") or "", delta.get("reasoning_content") or delta.get("reasoning") or ""
                if a or b or delta.get("tool_calls"):
                    reply.first = reply.first or time.time() - start
                if a or b:
                    text.append(a)
                    thinking.append(b)
                    if on_token:
                        on_token()
                for part in delta.get("tool_calls") or []:                    # these come in pieces too
                    at, name, function = part.get("index", len(calls)), part.get("id") or "", part.get("function") or {}
                    if name and at in calls and calls[at]["id"] not in ("", name):       # some engines number every call 0
                        at = max(calls) + 1
                    call, more = calls.setdefault(at, {"id": name, "name": "", "arguments": ""}), function.get("arguments") or ""
                    call["name"] = call["name"] or function.get("name") or ""
                    call["arguments"] += more if isinstance(more, str) else json.dumps(more)
                    if on_token:
                        on_token()
        if reply.finish is None:
            raise Unreachable("the answer stopped partway")
        reply.text, reply.thinking, reply.calls = "".join(text), "".join(thinking), [calls[k] for k in sorted(calls)]


# ---------------------------------------------------------------- the test

WORDS = ("river stone lamp orchard copper window market violin harbour pepper saddle lantern meadow anchor basket candle "
         "bridge cotton falcon garnet hammer island jacket kettle ladder mirror needle oyster pillow quarry").split()


def filler(tokens, rnd):
    """Made-up lines, different every time, so nothing is in the cache to begin with."""
    lines = []
    while tokens > 0:
        lines.append("Item %d: %s." % (rnd.randrange(10 ** 6), " ".join(rnd.choice(WORDS) for _ in range(12))))
        tokens -= 20
    return "\n".join(lines) + "\n"


def check(engine, tokens, rnd):
    """Reuse, growth and fork in one layout. -> how many of the three work"""
    top, area, code, other = (filler(n, rnd) for n in (tokens // 2, tokens // 2, tokens // 4, tokens // 4))
    ask = "What is the number of the first item? Reply with the number only."
    cold = engine.send([top, area])
    size = cold.prompt or tokens
    print("\n  Layout: %s" % engine.layout)
    print("    First read   {:,} tokens in {:.1f} s".format(size, cold.secs))
    passed = 0
    for name, reply, why in (("Reuse", engine.send([top, area], ask, 64), "every question would read the whole prompt again"),
                             ("Growth", engine.send([top, area, code]), "each ring would read everything above it again"),
                             ("Fork", engine.send([top, area, other]), "each step would read everything above it again")):
        if reply.cached is None:                                         # not reported, so judge by how soon it starts
            wait = lambda r: r.first or r.secs
            ok, seen = wait(reply) < wait(cold) * .6, "%.1f s to the first word" % wait(reply)
        else:
            ok, seen = reply.cached >= .9 * size, "{:,} of {:,} tokens reused".format(reply.cached, reply.prompt)
        passed += ok
        print("    %-12s %-36s %s" % (name, seen, "OK" if ok else "FAILED: " + why))
    return passed


def lasts(engine, tokens, rnd):
    """Load a prompt piece by piece, then ask about the last piece a moment apart, as happens in a walk when slots come free
    one by one. -> how many questions had to read it again, or None if the engine doesn't say"""
    text, got, asks, wrong = [filler(tokens, rnd), filler(3000, rnd)], [], [], []
    engine.load(text[:1])
    size = engine.load(text).size

    def one(i):
        try:
            got.append(engine.send(text, "Write %s short sentences about item %d." % ("ten" if i else "sixty", i + 1), 100 if i else 800))
        except Exception as e:
            wrong.append(e)

    for i in range(4):
        asks.append(threading.Thread(target=one, args=(i,)))
        asks[-1].start()
        time.sleep(.5)
    [t.join() for t in asks]
    if wrong:
        raise wrong[0]
    return None if any(r.cached is None for r in got) else sum(r.cached < .95 * size for r in got)


def test(engine, tokens, levels):
    rnd = random.Random()
    print("Testing %s at %s" % (engine.model, engine.url.geturl()))
    engine.send(["Be brief.\n"], "Say ready.", 16)                        # so that loading the model isn't counted
    scores = {}
    for engine.layout in LAYOUTS:
        scores[engine.layout] = check(engine, tokens, rnd)
        if scores[engine.layout] == 3:
            break
    engine.layout = max(scores, key=scores.get)
    engine.pair = False
    try:
        again = lasts(engine, tokens // 2, rnd)
        if again:
            print("    Lasts        {:<36} each piece would be read twice".format("%d of 4 questions read it again" % again))
            engine.pair = True
            paired = lasts(engine, tokens // 2, rnd)
            engine.pair = paired is not None and paired < again
            print("    in pairs     {:<36} {}".format("%d of 4 questions read it again" % paired, "OK" if engine.pair else "no better"))
        elif again == 0:
            print("    Lasts        {:<36} OK".format("every question found it"))
    except Exception as e:
        print("    Lasts        FAILED: %s" % str(e)[:200])
        return False

    print("\n  At once      Tokens per second      Prompt reused")
    base, best, top, flat, shared = [filler(tokens // 2, rnd), filler(tokens // 2, rnd)], 1, 0.0, 0, True
    for n in levels:
        engine.send(base)
        got, wrong, begin = [], [], time.time()

        def one(i):
            try:
                got.append(engine.send(base, "Write forty short sentences about item %d." % (i + 1), 400))
            except Exception as e:
                wrong.append((str(e) if isinstance(e, (Unreachable, Rejected)) else "%s: %s" % (type(e).__name__, e))[:200])
        threads = [threading.Thread(target=one, args=(i,)) for i in range(n)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        whole, started = time.time() - begin, min([r.first for r in got if r.first] or [0])
        rate = sum(r.made or 0 for r in got) / (whole - (started if started < whole / 2 else 0))       # getting going isn't part of the speed, unless it sends answers whole
        told = [r for r in got if r.cached is not None and r.prompt]
        reused = sum(r.cached for r in told) / sum(r.prompt for r in told) if told else None
        print("  %7d      %-22s %s" % (n, "{:,.0f}".format(rate), "not reported" if reused is None else "{:.0%}".format(reused)))
        if wrong:
            print("               {} of {} failed, so this is as far as it goes: {}".format(len(wrong), n, wrong[0]))
            break
        if reused is not None and reused < .9:
            shared = n > levels[0] and best > 1                              # it can only go this far
            print("               Beyond this point they don't share the prompt, so each one reads its own copy.")
            break
        if rate > top * 1.1:
            best, top, flat = n, rate, 0
        else:
            flat += 1
            if flat == 2:                                                # one poor reading can be chance
                break

    good = scores[engine.layout] == 3
    print('\nSuggested settings: "layout": "%s", "slots": %d%s' % (engine.layout, best, ', "pair": true' if engine.pair else ""))
    if not good:
        print("Prompts are not being reused properly. A walk would work, but it would spend its time re-reading.")
    if not shared:
        print("Requests don't share one copy of the prompt. That takes an engine with a shared cache, and enough memory for it.")
    if best == 1:
        print("Total output doesn't rise with more requests, so there is little to gain from asking many at once.")
    print("This engine suits GatlingTree." if good and best > 1 else "This engine is a poor fit as it is set up now.")
    return good and best > 1


def test_tools(engine, tokens):
    """The judge has to be able to call tools, and its conversation has to stay cached from one call to the next."""
    rnd = random.Random()
    number, top = str(rnd.randrange(10 ** 5, 10 ** 6)), [filler(tokens // 2, rnd), filler(tokens // 2, rnd)]
    tool = {"tools": [{"type": "function", "function": {"name": "look_up", "description": "Look up the number of a ship.",
                                                        "parameters": {"type": "object", "properties": {"ship": {"type": "string"}}, "required": ["ship"]}}}]}
    ask, passed = "What is the number of the ship called Harbour Violin? Look it up, then reply with the number only.", 0

    def line(name, seen, ok, why):
        nonlocal passed
        passed += bool(ok)
        print("    %-12s %-36s %s" % (name, seen, "OK" if ok else "FAILED: " + why))
    print("\n  Tools")
    try:
        first = engine.send(top, ask, engine.max_tokens, extra=tool)
        line("Call", "it asked for the tool" if first.calls else "it answered without the tool", first.calls, "the judge couldn't search or open files. The engine may need tool calling turned on")
        if not first.calls:
            return False
        second = engine.send(top, ask, engine.max_tokens, turns=first.carry_on([number] * len(first.calls)), extra=tool)
    except Rejected as e:
        line("Call", "the engine refused", False, str(e)[:300])
        return False
    line("Result", "it used what the tool showed" if number in second.text else "it said: %s" % second.text.strip()[:24], number in second.text, "it doesn't act on what a tool shows it")
    if second.cached is None:
        wait = lambda r: r.first or r.secs
        line("Reuse", "%.1f s to the first word" % wait(second), wait(second) < wait(first) * .6, "each look would read the whole conversation again")
    else:
        line("Reuse", "{:,} of {:,} tokens reused".format(second.cached, second.prompt), second.cached >= .9 * first.prompt, "each look would read the whole conversation again")
    return passed == 3


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--tokens", type=int, default=20000, help="size of the test prompt")
    ap.add_argument("--levels", default="1,8,32,64,128", help="how many requests to try at once")
    ap.add_argument("--judge", action="store_true", help="test the second tree's engine")
    a = ap.parse_args()
    open_many_files()
    engine = Engine(Review(a.folder, engine="judge" if a.judge else "engine").engine)
    try:
        good = test(engine, a.tokens, [int(n) for n in a.levels.split(",")])
        if a.judge and not test_tools(engine, a.tokens):
            print("\nThis engine can't be the judge as it is set up now.")
            good = False
        sys.exit(0 if good else 1)
    except (Unreachable, Rejected) as e:
        fail("the engine at %s didn't answer. %s" % (engine.url.geturl(), e))


if __name__ == "__main__":
    main()

"""A pretend engine for the tests: an OpenAI-style chat API with slots, a prompt cache that forgets, and faults on demand.

`saves` says where it keeps its place in a prompt, because real engines differ:
    system   at the end of the system text, so a longer system message can pick up from there
    turns    at the end of the whole prompt, so only a longer conversation can
    blocks   anywhere, to the nearest 64 characters
    nothing  never
    taken    at the end of the system text, and at the end of the whole prompt, but the next one to go on from there takes
             that place along. Reading past a spot where another prompt goes a different way, earlier or waiting its turn,
             leaves a place that lasts
"""
import collections
import http.server
import json
import socketserver
import threading
import time


class FakeEngine:
    def __init__(self, slots=8, saves="system", room=1000, read_speed=20e6, answer_time=lambda ask: .02, answer=None, reports=True, shares=1000, context=10 ** 9, numbers=True, refuses_above=10 ** 9):
        self.slots, self.saves, self.room, self.read_speed = slots, saves, room, read_speed
        self.answer_time, self.answer, self.reports = answer_time, answer, reports
        self.shares, self.context = shares, context                        # how many can use one copy of a prompt at once, and the longest prompt it takes
        self.refuses_above, self.here = refuses_above, 0                   # more requests than this at once are turned away
        self.numbers = numbers                                             # does it number its tool calls, or call each one 0 and send it whole?
        self.free, self.reader, self.lock = threading.Semaphore(slots), threading.Lock(), threading.Lock()
        self.cache = collections.OrderedDict()
        self.places, self.seen, self.waiting = {}, collections.deque(maxlen=300), []         # for "taken": where it can pick up -> does it last?
        self.log, self.running, self.peak, self.waited, self.down = [], 0, 0, 0, False
        self.read = 0                                                      # characters read, which is what the walk tries to save
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with fake.lock:
                    fake.here += 1
                    full = fake.here > fake.refuses_above
                try:
                    self.send_error(503) if full else fake.serve(self, body)
                finally:
                    with fake.lock:
                        fake.here -= 1

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads, request_queue_size = True, 512

            def handle_error(self, *a):                                    # a client that hangs up is normal here
                pass
        self.server = Server(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d/v1" % self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def find(self, text):
        """How much of this prompt is already known."""
        with self.lock:
            if self.saves == "taken":
                known = max((p for p in self.places if text.startswith(p)), key=len, default="")
                if known and not self.places[known]:
                    del self.places[known]
                return len(known)
            best = 0
            for known in list(self.cache):
                if self.saves == "blocks":
                    n = 0
                    for n, (a, b) in enumerate(zip(known, text)):
                        if a != b:
                            break
                    best = max(best, n // 64 * 64)
                elif text.startswith(known) and len(known) > best:
                    best = len(known)
                    self.cache.move_to_end(known)
            return best

    def keep(self, text, system, known):
        if self.saves == "nothing":
            return
        with self.lock:
            if self.saves == "taken":
                fork = max([n for n in (shared(text, other) for other in [*self.seen, *self.waiting]) if known < n < len(text)], default=0)
                if fork:
                    self.places[text[:fork]] = True
                if len(text) - known > 17000 and len(system) < .9 * len(text):       # and one a little before the end of a long conversation
                    self.places[text[:-1200]] = True
                self.places[text] = False
                self.places[system + "</system>"] = True                   # the end of the system message lasts
                self.seen.append(text)
                return
            for state in {"system": [system], "turns": [system + "</system>", text], "blocks": [text]}[self.saves]:
                self.cache[state] = True
                self.cache.move_to_end(state)
            while len(self.cache) > self.room:
                self.cache.popitem(last=False)

    def serve(self, web, body):
        if self.down:
            web.send_error(503)
            return
        messages = body["messages"]
        system = "<system>" + messages[0]["content"]
        text = system + "</system>" + "".join("<%s>%s%s</%s>" % (m["role"], m["content"], json.dumps(m["tool_calls"]) if m.get("tool_calls") else "", m["role"]) for m in messages[1:])
        ask = messages[-1]["content"] if body["max_tokens"] > 1 else None
        if len(text) + body["max_tokens"] > self.context:
            web.send_error(400, "too long for the context")
            return
        with self.lock:
            self.waited += self.running >= self.slots
        with self.free:
            with self.lock:
                self.running += 1
                self.peak = max(self.peak, self.running)
            try:
                with self.lock:
                    self.waiting.append(text)
                with self.reader:                                          # one prompt is read at a time
                    with self.lock:
                        self.waiting.remove(text)
                    known = self.find(text) if self.running <= self.shares else 0
                    time.sleep((len(text) - known) / self.read_speed + (.02 if self.saves == "taken" else 0))
                    self.read += len(text) - known
                    if not body.get("drop"):
                        self.keep(text, system, known)
                began = time.time()
                entry = {"pieces": [m["content"] for m in messages[:-1] if m["role"] != "assistant"], "ask": ask, "known": known, "size": len(text),
                         "limit": body["max_tokens"], "began": began, "running": self.running}
                with self.lock:
                    self.log.append(entry)
                words, finish = "", "length"
                if ask is not None:
                    time.sleep(self.answer_time(ask))
                    words, finish = self.answer(ask, body) if self.answer else (verdict("clean"), "stop")
                if words is None:                                          # hang up partway through
                    web.send_response(200)
                    web.end_headers()
                    web.wfile.write(b'data: {"choices": [{"delta": {"content": "{"}}]}\n\n')
                    return
                calls = words["calls"] if isinstance(words, dict) else []
                words = "" if calls else words
                usage = {"prompt_tokens": len(text), "completion_tokens": max(1, len(words) // 4)}
                if self.reports:
                    usage["prompt_tokens_details"] = {"cached_tokens": known}
                web.send_response(200)
                web.send_header("Content-Type", "text/event-stream")
                web.end_headers()
                pieces = []
                for n, (name, arguments) in enumerate(calls):                 # tool calls arrive in pieces, like text
                    whole = arguments if isinstance(arguments, str) else json.dumps(arguments)
                    if not self.numbers:
                        pieces.append({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call%d" % n, "type": "function", "function": {"name": name, "arguments": whole}}]}}]})
                        continue
                    pieces += [{"choices": [{"delta": {"tool_calls": [{"index": n, "id": "call%d" % n, "type": "function", "function": {"name": name, "arguments": whole[:7]}}]}}]},
                               {"choices": [{"delta": {"tool_calls": [{"index": n, "function": {"arguments": whole[7:]}}]}}]}]
                for event in ({"choices": [{"delta": {"reasoning_content": "hmm"}}]}, *pieces, {"choices": [{"delta": {"content": words}, "finish_reason": None}]},
                              {"choices": [{"delta": {}, "finish_reason": finish}]}, {"choices": [], "usage": usage}):
                    web.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
                web.wfile.write(b"data: [DONE]\n\n")
                entry["ended"] = time.time()
            finally:
                with self.lock:
                    self.running -= 1

    def questions(self):
        return [e for e in self.log if e["ask"] is not None]

    def loads(self):
        return [e for e in self.log if e["ask"] is None]


def shared(a, b):
    """How many characters two texts have in common at the start."""
    low, high = 0, min(len(a), len(b))
    while low < high:
        middle = (low + high + 1) // 2
        low, high = (middle, high) if a[:middle] == b[:middle] else (low, middle - 1)
    return low


def verdict(kind, **more):
    return json.dumps(dict({"verdict": kind, "severity": "none", "rule": "", "location": "", "evidence": "", "explanation": "Checked.", "other_issues": []}, **more))

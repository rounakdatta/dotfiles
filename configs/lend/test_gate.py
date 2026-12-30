"""python3 test_gate.py: where a browser that is lent gets to, and where not. Needs no browser."""
import contextlib, http.server, socket, threading

import gate

LEADS = {  # what names lead to, as their owners would have it
    "page.test": ["93.184.215.14"], "mybank.test": ["93.184.215.14"], "www.google.com": ["93.184.215.14"], "six.test": ["2606:4700::1111"], "both.test": ["127.0.0.1", "93.184.215.14", "::1"], "home.test": ["100.99.99.99"],
    "here.test": ["127.0.0.1"], "here6.test": ["::1"], "mapped.test": ["::ffff:127.0.0.1"], "mapped10.test": ["::ffff:10.0.0.1"], "zero.test": ["0.0.0.0"], "ten.test": ["10.43.0.1"],
    "nat.test": ["64:ff9b::7f00:1", "64:ff9b::10.43.0.1", "64:ff9b:1::1"], "tail.test": ["100.64.0.7"], "tail6.test": ["fd7a:115c:a1e0::7"], "cloud.test": ["169.254.169.254"], "link.test": ["fe80::1"], "lan.test": ["192.168.1.1", "172.16.0.1"]}
real, asked, bad = socket.getaddrinfo, [], []


def look(name, port, *args, **more):
    asked.append(name)
    return [x for to in LEADS.get(name.rstrip("."), [name]) for x in real(to, port, *args, **more)]


socket.getaddrinfo = look


def check(what, right, *saw):
    print("ok  " if right else "BAD ", what, *([] if right else saw), flush=True)
    bad.extend([] if right else [what])


def where(name, port=443, closed=("bank.test",)):
    try:
        return [to[0] for _, to in gate.addresses(name, port, lambda: "100.99.99.99", closed)]
    except PermissionError:
        return "closed"


check("a page on the internet", where("page.test") == where("page.test", 80) == ["93.184.215.14"] and where("six.test") == ["2606:4700::1111"])
check("the private sites, and only as a page", where("home.test") == ["100.99.99.99"] and where("home.test", 80) == [])
for name in sorted(x for x in LEADS if where(x) == []):
    check(f"{name}: {', '.join(LEADS[name])}", True)
check("  and that is all that lead here", {x for x in LEADS if where(x)} == {"page.test", "mybank.test", "www.google.com", "six.test", "both.test", "home.test"}, {x: where(x) for x in LEADS})
check("a name that leads out and in goes out only", where("both.test") == ["93.184.215.14"], where("both.test"))
for port in 22, 25, 6443, 8080, 8443, 10250:
    check(f"port {port}, which may answer from inside only", where("page.test", port) == "closed")
for name in "bank.test", "www.bank.test", "BANK.test", "bank.test.", "a.b.Bank.Test.":
    check(f"a closed site, {name}", where(name) == "closed")
check("no other for its likeness", where("mybank.test") == where("www.google.com", closed=["google.com"]) == ["93.184.215.14"] and where("mail.google.com", closed=["google.com"]) == "closed")


# -- in its own words --------------------------------------------------------------------------------

class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200), self.end_headers(), self.wfile.write(b"x" * 3_000_000 if self.path == "/much" else b"hello")

    log_message = lambda *_: None


page = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
threading.Thread(target=page.serve_forever, daemon=True).start()
gate.PORTS = 80, 443, page.server_address[1]
rules = {"closed": []}


def closed():
    if rules["closed"] is None:
        raise PermissionError("not lent")
    return rules["closed"]


at = gate.Gate(("127.9.9.9", 0), lambda: "100.99.99.99", closed).server_address


def say(first, then=b""):
    with socket.create_connection(at, 5) as s:
        s.settimeout(5)
        s.sendall(first)
        got = b""
        with contextlib.suppress(OSError):
            while part := s.recv(1 << 16):
                got += part
                if then and len(got) >= 12:
                    s.sendall(then)
                    then = b""
        return got


def through(name, path="/", port=page.server_address[1]):
    return say(b"\5\1\0\5\1\0\3" + bytes([len(name)]) + name.encode() + port.to_bytes(2, "big"), f"GET {path} HTTP/1.0\r\n\r\n".encode())


got = through("here.test")
check("this computer's own page is not to be had", got[:4] == b"\5\0\5\2", got[:40])
door, gate.addresses = gate.addresses, lambda *a: [(socket.AF_INET, page.server_address)]  # (as if it were out there)
check("a page comes whole", through("page.test").endswith(b"hello") and len(through("page.test", "/much")) > 3_000_000)
gate.addresses, asked[:] = door, []
through("both.test")
check("a name is looked up once, so its answer can't change in between", asked.count("both.test") == 1, asked)
rules["closed"] = None
check("not lent: nothing goes through", through("page.test")[:4] == b"\5\0\5\2")
for what in b"", b"GET / HTTP/1.1\r\n\r\n", b"\5\1\0\5\1\0\1\x7f\0\0\1\0\x50", b"\5\1\0\5\2\0\3\1a\0\x50", b"\5\1\0\5\1\0\3\2\xff\xff\0\x50", b"\4\1\0\x50\x7f\0\0\1\0":
    s, got = socket.create_connection(at, 5), b""
    with contextlib.suppress(OSError):  # (it may hang up before all is said)
        s.sendall(what), s.shutdown(socket.SHUT_WR)
    with contextlib.suppress(ConnectionError):
        while part := s.recv(4096):
            got += part
    check(f"other words get no further: {what[:14]!r}", got in (b"", b"\5\0", b"\5\0\5\4\0\1" + bytes(6), b"\5\0\5\2\0\1" + bytes(6)), got)
check("it is still there", gate.up(at))
raise SystemExit(f"{len(bad)} bad: {bad}" if bad else print("all right"))

"""The one way out of a browser that is lent: to web pages on the internet and to the private sites, and nowhere else.

Such a browser sends all it has through here and can't look up a name itself (browser.flags). So the address
that is looked at is the one that is gone to. A name that leads to this computer, to its network, or to a
port that answers only from inside gets nowhere, whatever else it leads to and however often that changes.
"""
import contextlib, ipaddress, socket, socketserver, threading, time

PORTS, PATIENCE = (80, 443), 10  # (seconds, for each address of a name)
NET = ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("2000::/3")  # (of IPv6 only what is given out: beside it are ways back in)
OPEN = "www.google.com", "challenges.cloudflare.com", "cdnjs.cloudflare.com"  # other sites need these, for captchas and scripts


def within(name, sites):
    """Is this one of these sites, or something below one?"""
    name = name.lower().rstrip(".")
    return name not in OPEN and any(name == x or name.endswith(f".{x}") for x in sites)


def addresses(name, port, door, closed):
    """Where a browser may go for this name. `door()` is the address of the private sites."""
    if port not in PORTS or within(name, closed):
        raise PermissionError("closed")
    found = [(family, to, ipaddress.ip_address(to[0])) for family, _, _, _, to in socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)]
    return [(family, to) for family, to, ip in found if ip.is_global and any(ip in x for x in NET) or port == 443 and to[0] == door()]


def connect(*where):
    problem = PermissionError("only this computer's network")
    for family, to in addresses(*where):
        s = socket.socket(family, socket.SOCK_STREAM)
        s.settimeout(PATIENCE)
        try:
            s.connect(to)
            return s
        except OSError as e:
            s.close()
            problem = e
    raise problem


def take(s, n):
    data = b""
    while len(data) < n:
        if not (part := s.recv(n - len(data))):
            raise ConnectionError("gone")
        data += part
    return data


def carry(a, b):
    """What a says goes to b, until one of them hangs up."""
    with contextlib.suppress(OSError):
        while data := a.recv(1 << 16):
            b.sendall(data)
    for s in a, b:
        with contextlib.suppress(OSError):
            s.shutdown(socket.SHUT_RDWR)


class Gate(socketserver.ThreadingTCPServer):
    """At `at`, in the words of SOCKS 5. `closed()` are the sites that are closed now; PermissionError: all are."""
    allow_reuse_address = daemon_threads = True
    request_queue_size = 128

    def __init__(self, at, door, closed):
        self.door, self.closed = door, closed
        super().__init__(at, Way)
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Way(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(20)
            take(self.request, take(self.request, 2)[1])
            self.request.sendall(b"\5\0")  # (no password)
            if take(self.request, 4) != b"\5\1\0\3":  # (a connection, to a name: Chrome asks for nothing else)
                return
            name, port = take(self.request, take(self.request, 1)[0]).decode(), int.from_bytes(take(self.request, 2), "big")
            try:
                there = connect(name, port, self.server.door, self.server.closed())
            except (OSError, ValueError) as e:
                return self.request.sendall(b"\5" + (b"\2" if isinstance(e, PermissionError) else b"\4") + b"\0\1" + bytes(6))
            with there:
                self.request.sendall(b"\5\0\0\1" + bytes(6))
                [s.settimeout(None) for s in (self.request, there)]
                back = threading.Thread(target=carry, args=(there, self.request), daemon=True)
                back.start()
                carry(self.request, there)
                back.join()
        except (OSError, ValueError):
            pass


def up(at):
    """Does it answer? `lend run` starts again within 10 seconds when it ends."""
    for _ in range(12):
        with contextlib.suppress(OSError):
            socket.create_connection(at, 1).close()
            return True
        time.sleep(1)
    return False

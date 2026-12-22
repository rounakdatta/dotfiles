"""The bookshelf on this Mac: a copy of books.taptappers.club, served on the local network.

books.taptappers.club (homelab.setup kubernetes/apps/bookshelf) is the shelf.
This keeps a copy of it in a folder here, ~/Books, and serves that copy at
http://trueswiftie.local:8000/books/ on whatever network the Mac is on. The old
iPad reads from it over Wi-Fi without the internet, and without the certificate
profile: the page is plain HTTP, and iOS 9 trusts nothing the shelf's HTTPS
chains to.

The copy follows the shelf. Every five minutes, and whenever someone opens the
page, it reads the shelf's list: a book that arrived there is downloaded, and
one that left it goes to the Trash. Nothing else in the folder is touched and
nothing goes from here to the shelf (shelve does that), so a book deleted here
comes back while it is still on the shelf.

The page is the shelf's own, read-only, behind the same password: the pass
entry books.taptappers.club. Reading it may ask for the GPG passphrase, so it
is then kept in the login keychain, and a restart (a login, a switch) never
waits on that prompt.

Usage: mirror.py [--port N] [--shelf URL] folder
($BOOKSHELF_PASSWORD, when set, stands in for the keychain and pass.)
"""
import argparse
import base64
import contextlib
import email.utils
import errno
import functools
import hashlib
import hmac
import html
import http.client
import http.cookies
import json
import os
import re
import shutil
import socket
import socketserver
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SHELF = "https://books.taptappers.club"
PASS_ENTRY = "books.taptappers.club"
KEYCHAIN_ITEM = ["-s", "books.taptappers.club", "-a", "bookshelf-mirror"]
EVERY = 5 * 60  # seconds between two reads of the shelf's list
SOONEST = 30  # opening the page reads it again, but not more often than this
ASK_PASS_EVERY = 6 * 3600  # pass may pop a GPG prompt, so it is asked this rarely
STATE = ".mirror.json"  # in the folder: what the shelf listed the last time
COOKIE = "shelf"
YEAR = 365 * 24 * 3600

NS = {
    "c": "urn:oasis:names:tc:opendocument:xmlns:container",
    "dc": "http://purl.org/dc/elements/1.1/",
}
# The shelf's page links each book as /books/<quoted name>, the same URL
# shelve uploads to, and quoting leaves no quote mark inside the href.
BOOK_LINK = re.compile(r'<a href="/books/([^"?#]+)"')


def log(message):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), message, flush=True)


# The password -------------------------------------------------------------

def keychain_read():
    out = subprocess.run(["/usr/bin/security", "find-generic-password", *KEYCHAIN_ITEM, "-w"],
                         capture_output=True, text=True)
    return out.stdout.rstrip("\n") if out.returncode == 0 else ""


def keychain_write(password):
    # `security -i` takes the command on stdin, and -X the password as hex, so
    # the password never sits in an argument list for ps to show.
    command = f"add-generic-password -U {' '.join(KEYCHAIN_ITEM)} -X {password.encode().hex()}\n"
    subprocess.run(["/usr/bin/security", "-i"], input=command, capture_output=True, text=True)
    if keychain_read() != password:
        log("Could not keep the password in the login keychain; pass will be asked again at the next start.")


def pass_read():
    """The first line of the pass entry, or "" if pass can't give it."""
    log(f"Reading the password from pass {PASS_ENTRY}; GPG may ask for its passphrase.")
    try:
        out = subprocess.run(["pass", "show", PASS_ENTRY], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"pass did not run: {e}")
        return ""
    if out.returncode != 0 or not out.stdout:
        log(f"pass gave no password: {out.stderr.strip()}")
        return ""
    return out.stdout.splitlines()[0]


class Password:
    """The shelf's password, and the cookie that proves it on this Mac."""

    def __init__(self):
        self.fixed = "BOOKSHELF_PASSWORD" in os.environ
        self.asked = None  # when pass was last read, on the monotonic clock
        self.set(os.environ.get("BOOKSHELF_PASSWORD", ""))

    def set(self, value):
        self.value = value
        # Not the homelab's cookie: this one crosses the Wi-Fi in the clear, so
        # one picked up here must not also open the public shelf.
        self.session = hmac.new(value.encode(), b"bookshelf session, trueswiftie", hashlib.sha256).hexdigest()

    def load(self):
        """Whether there is a password, looking for one if not: the keychain, then pass."""
        if not self.value and not self.fixed:
            self.set(keychain_read())
        return bool(self.value) or self.reread()

    def reread(self):
        """Read pass again, as when the shelf refused the password. True if that changed it."""
        now = time.monotonic()
        if self.fixed or (self.asked is not None and now - self.asked < ASK_PASS_EVERY):
            return False
        self.asked = now
        fresh = pass_read()
        if not fresh or fresh == self.value:
            return False
        keychain_write(fresh)
        self.set(fresh)
        return True


# The folder ---------------------------------------------------------------

def valid_name(name):
    return (name.lower().endswith(".epub") and not name.startswith(".")
            and name == os.path.basename(name) and "\\" not in name and "\0" not in name
            and len(name.encode()) <= 240)


def books_in(folder):
    """{filename: (path, mtime)} for the EPUBs in the folder, newest first."""
    found = {}
    with contextlib.suppress(OSError):
        for entry in os.scandir(folder):
            if valid_name(entry.name) and entry.is_file():
                found[entry.name] = (entry.path, entry.stat().st_mtime)
    return dict(sorted(found.items(), key=lambda item: item[1][1], reverse=True))


def is_epub(path):
    with contextlib.suppress(Exception), zipfile.ZipFile(path) as z:
        return "META-INF/container.xml" in z.namelist()
    return False


@functools.lru_cache(maxsize=1024)
def metadata(path, mtime):
    """(title, author) from the EPUB's package file; the filename if it can't be read.

    mtime is only there for the cache key, so a replaced file is read again.
    """
    title, author = os.path.splitext(os.path.basename(path))[0], ""
    with contextlib.suppress(Exception):
        with zipfile.ZipFile(path) as z:
            rootfile = ET.fromstring(z.read("META-INF/container.xml")).find(".//c:rootfile", NS)
            package = ET.fromstring(z.read(rootfile.get("full-path")))
            title = package.findtext(".//dc:title", "", NS).strip() or title
            author = package.findtext(".//dc:creator", "", NS).strip()
    return title, author


# Following the shelf ------------------------------------------------------

class Refused(Exception):
    """The shelf turned the password down."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect only ever leads to the login page


OPENER = urllib.request.build_opener(_NoRedirects)


def describe(error):
    if isinstance(error, urllib.error.HTTPError):
        return f"it answered {error.code}"
    if isinstance(error, urllib.error.URLError):
        return str(error.reason)
    return str(error) or type(error).__name__


class Mirror:
    def __init__(self, folder, shelf, password):
        self.folder = folder
        self.shelf = shelf.rstrip("/")
        self.name = urllib.parse.urlsplit(self.shelf).netloc  # books.taptappers.club, for the page
        self.password = password
        self.wake = threading.Event()
        self.tried = 0.0  # the last read of the list, on the monotonic clock
        self.synced = None  # the last read that worked, as a wall-clock time
        self.trouble = "Not copied from the shelf yet."
        self.listed = self.load_state()[0]  # the shelf's order, newest first, for the page
        self.failures = {}  # book: why it last failed to copy, so a repeat isn't logged again

    def run(self):
        with contextlib.suppress(OSError):
            for name in os.listdir(self.folder):
                if name.startswith(".partial."):  # left by a download that never finished
                    os.remove(os.path.join(self.folder, name))
        while True:
            self.tried = time.monotonic()
            try:
                self.sync()
            except Exception as e:  # a bug here must not stop the copy, or the page
                self.problem(f"The copy failed: {e!r}")
            self.wake.wait(EVERY)
            self.wake.clear()

    def poke(self):
        """Read the shelf's list soon, unless it was read a moment ago."""
        if time.monotonic() - self.tried > SOONEST:
            self.wake.set()

    def sync(self):
        os.makedirs(self.folder, exist_ok=True)
        if not self.password.load():
            return self.problem(f"Waiting for the password, pass {PASS_ENTRY} on the Mac.")
        try:
            failed = self.follow(self.read_list())
        except Refused:
            return self.problem(f"The shelf turned down the password in pass {PASS_ENTRY}.")
        except (OSError, ValueError, http.client.HTTPException) as e:  # URLError is an OSError
            return self.problem(f"Couldn't read the shelf ({describe(e)}).")
        self.synced = time.time()
        if failed:
            self.problem(f"{failed} of its books didn't copy; trying again in five minutes.")
        elif self.trouble:
            self.trouble = None
            log("In step with the shelf.")

    def problem(self, message):
        if message != self.trouble:
            log(message)
        self.trouble = message

    def get(self, path):
        credentials = base64.b64encode(f"mirror:{self.password.value}".encode()).decode()
        request = urllib.request.Request(self.shelf + path, headers={"Authorization": "Basic " + credentials})
        try:
            return OPENER.open(request, timeout=60)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise Refused() from None
            raise

    def read_list(self):
        try:
            return self.listing()
        except Refused:
            if self.password.reread():  # pass may hold a newer password than the keychain
                return self.listing()
            raise

    def listing(self):
        """The names of the books on the shelf, newest first, read off its page."""
        with self.get("/") as response:
            page = response.read(4 << 20).decode("utf-8", "replace")
        if "<h1>Bookshelf</h1>" not in page or 'action="/login"' in page:
            raise ValueError("its page is not the list of books")
        names = (urllib.parse.unquote(quoted) for quoted in BOOK_LINK.findall(page))
        return list(dict.fromkeys(name for name in names if valid_name(name)))

    def follow(self, listed):
        """Bring the folder in line with the shelf. Returns how many books failed to copy."""
        here = books_in(self.folder)
        failed = 0
        for name in listed:  # newest first: the book just shelved is likely the one wanted
            if name in here:
                continue
            try:
                self.download(name)
                self.failures.pop(name, None)
                log(f"Copied {name}")
            except (OSError, ValueError, http.client.HTTPException) as e:
                failed += 1
                if self.failures.get(name) != describe(e):
                    self.failures[name] = describe(e)
                    log(f"Didn't copy {name}: {describe(e)}")
        # An empty list removes nothing: a shelf that lost its volume should not
        # empty this copy as well.
        if not listed:
            return failed
        previously, leaving = self.load_state()
        still_leaving = []  # failed to go to the Trash: tried again next time
        for name in sorted(set(previously + leaving) - set(listed)):
            if name in here and not self.trash(name):
                still_leaving.append(name)
        self.listed = listed
        try:
            self.save_state(listed, still_leaving)
        except OSError as e:
            log(f"Couldn't save {STATE}: {e}")
        return failed

    def download(self, name):
        partial = os.path.join(self.folder, ".partial." + name)  # hidden from the page until whole
        try:
            with self.get("/books/" + urllib.parse.quote(name)) as response, open(partial, "wb") as f:
                expected = response.headers.get("Content-Length")
                shutil.copyfileobj(response, f, 1 << 20)
            if expected is not None and os.path.getsize(partial) != int(expected):
                raise ValueError("it arrived cut short")
            if not is_epub(partial):
                raise ValueError("it is not an EPUB")
            os.replace(partial, os.path.join(self.folder, name))
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.remove(partial)

    def trash(self, name):
        done = subprocess.run(["/usr/bin/trash", os.path.join(self.folder, name)], capture_output=True, text=True)
        if done.returncode == 0:
            log(f"Off the shelf, so moved to the Trash: {name}")
            return True
        log(f"Off the shelf, but not moved to the Trash: {name} ({done.stderr.strip()})")
        return False

    def load_state(self):
        """(what the shelf listed last time, what has left it but is not in the Trash yet).

        Only for this shelf: a folder that followed another one starts afresh.
        """
        with contextlib.suppress(OSError, ValueError, TypeError, KeyError):
            with open(os.path.join(self.folder, STATE)) as f:
                state = json.load(f)
            if state["shelf"] == self.shelf:
                return list(state["listed"]), list(state["leaving"])
        return [], []

    def save_state(self, listed, leaving):
        path = os.path.join(self.folder, STATE)
        with open(path + ".tmp", "w") as f:
            json.dump({"shelf": self.shelf, "listed": listed, "leaving": leaving}, f, indent=1)
        os.replace(path + ".tmp", path)

    def note(self):
        """One line on how fresh the copy is, for the foot of the page."""
        if self.synced is None:
            return self.trouble
        when = time.localtime(self.synced)
        at = time.strftime("%H:%M" if when[:3] == time.localtime()[:3] else "%-d %b, %H:%M", when)
        if self.trouble:
            return f"Copied from {self.name} at {at}. {self.trouble}"
        return f"Copied from {self.name}, up to date as of {at}."


# The page -----------------------------------------------------------------

PAGE = """<!doctype html>
<html><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bookshelf</title>
<link rel="icon" href="data:,">
<style>
  body {{ margin: 0; background: #f7f3ea; color: #2b2622; font-family: Georgia, serif; }}
  main {{ max-width: 620px; margin: 0 auto; padding: 40px 20px 64px; }}
  h1 {{ font-weight: normal; font-size: 32px; margin: 0 0 8px; }}
  p {{ color: #7a7066; font-size: 17px; line-height: 1.4; margin: 0 0 28px; }}
  p.error {{ color: #a1432f; }}
  a {{ display: block; padding: 18px 6px; border-top: 1px solid #e2dacb; color: inherit; text-decoration: none; }}
  a.last {{ border-bottom: 1px solid #e2dacb; }}
  a:active {{ background: #ebe3d4; }}
  .title {{ font-size: 21px; line-height: 1.3; }}
  .author {{ font-size: 16px; color: #7a7066; margin-top: 4px; }}
  input, button {{ font-family: Georgia, serif; font-size: 21px; border-radius: 0; -webkit-appearance: none; }}
  input {{ display: block; width: 100%; box-sizing: border-box; padding: 12px; margin: 0 0 16px;
           border: 1px solid #d6cdbc; background: #fffdf8; color: inherit; }}
  button {{ padding: 12px 28px; border: 0; background: #2b2622; color: #f7f3ea; }}
  p.note {{ font-size: 15px; margin: 36px 0 0; }}
</style>
</head>
<body ontouchstart="">
<main>
<h1>Bookshelf</h1>
{body}
</main>
</body></html>
"""

LOGIN = """<p{cls}>{message}</p>
<form method="post" action="/books/login">
<input type="password" name="password" autofocus>
<button type="submit">Open</button>
</form>"""

_guessing = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server_version = "bookshelf"
    sys_version = ""
    mirror = None  # set in main()

    def do_GET(self):
        self.respond(send_body=True)

    def do_HEAD(self):
        self.respond(send_body=False)

    def respond(self, send_body):
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if path == "/robots.txt":
            return self.send(b"User-agent: *\nDisallow: /\n", "text/plain; charset=utf-8", send_body)
        if path in ("/", "/books"):
            return self.redirect("/books/")
        if not path.startswith("/books/"):
            return self.send_error(404)
        if not self.mirror.password.value:
            # Never an open shelf: without its password, there is no shelf.
            body = f'<p class="error">{html.escape(self.mirror.note())}</p>'
            return self.send(self.page(body), "text/html; charset=utf-8", send_body, status=503)
        if not self.signed_in():
            if "Authorization" in self.headers:
                return self.send_error(401)  # a client with the wrong password, not a browser to redirect
            if path == "/books/":
                return self.send(self.page(self.login_form()), "text/html; charset=utf-8", send_body)
            return self.redirect("/books/")
        books = books_in(self.mirror.folder)
        name = path.removeprefix("/books/")
        if path == "/books/":
            self.mirror.poke()
            self.send(self.page(self.shelf_body(books)), "text/html; charset=utf-8", send_body)
        elif name in books:
            self.send_book(books[name][0], send_body)
        else:
            self.send_error(404)

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path != "/books/login":
            return self.send_error(404)
        if not self.mirror.password.value:
            return self.respond(send_body=True)
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= 4096:
            return self.send_error(413)
        form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        if not self.password_ok(form.get("password", [""])[0]):
            log(f"Wrong password from {self.client_address[0]}")
            return self.send(self.page(self.login_form(wrong=True)), "text/html; charset=utf-8", True, status=401)
        log(f"Signed in: {self.client_address[0]}")
        expires = email.utils.formatdate(time.time() + YEAR, usegmt=True)
        self.send_response(303)
        self.send_header("Location", "/books/")
        # No Secure: the page is plain HTTP, which is the point of it.
        self.send_header("Set-Cookie", f"{COOKIE}={self.mirror.password.session}; Max-Age={YEAR}; "
                                       f"Expires={expires}; Path=/books; HttpOnly; SameSite=Lax")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def password_ok(self, candidate):
        """Whether candidate is the password. A wrong guess costs two seconds, one at a time."""
        password = self.mirror.password.value
        if password and hmac.compare_digest(candidate.encode(), password.encode()):
            return True
        with _guessing:
            time.sleep(2)
        return False

    def signed_in(self):
        with contextlib.suppress(http.cookies.CookieError):
            jar = http.cookies.SimpleCookie(self.headers.get("Cookie", ""))
            if COOKIE in jar and hmac.compare_digest(jar[COOKIE].value, self.mirror.password.session):
                return True
        scheme, _, credentials = self.headers.get("Authorization", "").partition(" ")
        if scheme.lower() == "basic":
            with contextlib.suppress(ValueError, UnicodeDecodeError):
                return self.password_ok(base64.b64decode(credentials).decode().partition(":")[2])
        return False

    def login_form(self, wrong=False):
        if wrong:
            return LOGIN.format(cls=' class="error"', message="That's not it. Try again.")
        return LOGIN.format(cls="", message="Enter the password to open the shelf.")

    def shelf_body(self, books):
        # The shelf's order, which is newest first there. A book shelved from
        # this Mac kept its download date, so the dates here can't give it.
        order = [name for name in self.mirror.listed if name in books]
        order += [name for name in books if name not in self.mirror.listed]
        rows = []
        for i, name in enumerate(order):
            path, mtime = books[name]
            title, author = metadata(path, mtime)
            byline = f'<div class="author">{html.escape(author)}</div>' if author else ""
            last = ' class="last"' if i == len(order) - 1 else ""
            rows.append(f'<a{last} href="/books/{urllib.parse.quote(name)}">'
                        f'<div class="title">{html.escape(title)}</div>{byline}</a>')
        hint = ("Tap a book, then tap Open in iBooks." if books
                else f"No books here yet. They arrive a few minutes after they go on {self.mirror.name}.")
        note = f'<p class="note">{html.escape(self.mirror.note())}</p>'
        return f"<p>{hint}</p>\n" + "\n".join(rows) + "\n" + note

    def page(self, body):
        return PAGE.format(body=body).encode()

    def send(self, body, ctype, send_body, status=200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def send_book(self, path, send_body):
        try:
            f = open(path, "rb")
        except OSError:
            return self.send_error(404)  # gone to the Trash a moment ago
        with f, contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.send_response(200)
            self.send_header("Content-Type", "application/epub+zip")
            self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
            self.end_headers()
            if send_body:
                shutil.copyfileobj(f, self.wfile)

    def redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def end_headers(self):
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def log_request(self, code="-", size="-"):
        pass  # launchd never rotates the log, so only sign-ins, errors and the copy's news go in it


class Server(ThreadingHTTPServer):
    """IPv4 and IPv6 on one socket: trueswiftie.local resolves to both."""
    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        # Not HTTPServer.server_bind, which looks the address up in DNS first.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = socket.gethostname(), self.server_address[1]


def serve(port):
    said = False
    while True:
        try:
            server = Server(("::", port), Handler)
            break
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
            if not said:
                log(f"Port {port} is in use; trying again every 30 seconds.")
                said = True
            time.sleep(30)  # rather than exit, which launchd would retry every ten seconds
    log(f"Serving {Handler.mirror.folder} on port {port}, at /books/")
    server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description="Copy the bookshelf into a folder, and serve it on the local network.")
    parser.add_argument("folder")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--shelf", default=SHELF, help=f"the shelf to copy (default: {SHELF})")
    args = parser.parse_args()
    folder = os.path.abspath(os.path.expanduser(args.folder))
    os.makedirs(folder, exist_ok=True)
    Handler.mirror = Mirror(folder, args.shelf, Password())
    threading.Thread(target=Handler.mirror.run, name="mirror", daemon=True).start()
    serve(args.port)


if __name__ == "__main__":
    main()

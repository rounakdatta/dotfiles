"""One command on the other computer. Whatever it says and however long it takes, it fills nothing here and holds nobody up."""
import contextlib, subprocess, threading


def tail(stream):
    """Reads all of it, and keeps its last few words: what the function that this gives returns."""
    said = [b""]

    def read():
        with contextlib.suppress(ValueError, OSError):  # (closed meanwhile)
            while part := stream.read1(1 << 16):
                said[0] = (said[0] + part)[-4096:]

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    return lambda: (thread.join(5), said[0].decode(errors="replace").strip()[-200:])[1]


def hear(command, f, most, timeout, given=b"", env=None):
    """Runs it and writes what it says into a file, but no more than `most`. Returns how much. `given`, bytes or a
    file, is what it reads. ValueError: it failed, or took too long. ConnectionError: it was never there, or is gone."""
    p = subprocess.Popen(command, stdin=subprocess.PIPE if isinstance(given, bytes) else given, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    said, late, left = tail(p.stderr), [], most
    timer = threading.Timer(timeout, lambda: (late.append(True), p.kill()))
    timer.daemon = True  # (whoever ends meanwhile doesn't wait for it)
    timer.start()
    try:
        if p.stdin:
            with contextlib.suppress(BrokenPipeError), p.stdin:
                p.stdin.write(given)
        while left > 0 and (part := p.stdout.read(min(left, 1 << 20))):
            f.write(part)
            left -= len(part)
        p.stdout.close()  # (whoever says more than that hears nothing any more)
        if p.wait() and left:
            if late:
                raise ValueError(f"not done after {timeout} s")
            raise (ConnectionError if p.returncode == 255 else ValueError)(said() or f"it ended with {p.returncode}")
    finally:
        timer.cancel()
        p.kill()
        p.wait()
    return most - left

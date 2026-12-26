import os
import signal
import subprocess
import sys
import threading
import time

from testutils import assert_raises

is_unix = not sys.platform.startswith("win")
if is_unix:

    def echo(text):
        return ["echo", text]

    def sleep(secs):
        return ["sleep", str(secs)]
else:

    def echo(text):
        return ["cmd", "/C", f"echo {text}"]

    def sleep(secs):
        # TODO: make work in a non-unixy environment (something with timeout.exe?)
        return ["powershell", "/C", "sleep", str(secs)]


p = subprocess.Popen(echo("test"))

assert p.returncode is None

# Process startup may exceed 100 ms on a busy runner. Keep testing poll()
# without assuming when the child gets scheduled.
try:
    deadline = time.monotonic() + 30
    while p.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert p.returncode == 0
finally:
    if p.returncode is None:
        p.kill()
    p.wait()

p = subprocess.Popen(sleep(2))

assert p.poll() is None

with assert_raises(subprocess.TimeoutExpired):
    assert p.wait(1)

p.wait()

assert p.returncode == 0

p = subprocess.Popen(echo("test"), stdout=subprocess.PIPE)
p.wait()


assert p.stdout.read().strip() == b"test"

p = subprocess.Popen(sleep(2))
p.terminate()
p.wait()
if is_unix:
    assert p.returncode == -signal.SIGTERM
else:
    assert p.returncode == 1

p = subprocess.Popen(sleep(2))
p.kill()
p.wait()
if is_unix:
    assert p.returncode == -signal.SIGKILL
else:
    assert p.returncode == 1

p = subprocess.Popen(echo("test"), stdout=subprocess.PIPE)
(stdout, stderr) = p.communicate()
assert stdout.strip() == b"test"

p = subprocess.Popen(sleep(5), stdout=subprocess.PIPE)
with assert_raises(subprocess.TimeoutExpired):
    p.communicate(timeout=1)

if is_unix:
    # preexec_fn runs Python in the child, so fork_exec() has to run the at-fork
    # hooks and make the calling thread the child's main thread, like os.fork().
    forks = []
    os.register_at_fork(
        before=lambda: forks.append("before"),
        after_in_parent=lambda: forks.append("parent"),
        after_in_child=lambda: forks.append("child"),
    )

    def preexec():
        signal.signal(signal.SIGUSR1, signal.SIG_IGN)
        assert threading.current_thread() is threading.main_thread()
        os.write(1, " ".join(forks).encode() + b"\n")

    outputs = []

    def check_output(**kwargs):
        outputs.append(subprocess.check_output(echo("test"), **kwargs))

    for kwargs in ({"preexec_fn": preexec}, {}):
        thread = threading.Thread(target=check_output, kwargs=kwargs)
        thread.start()
        thread.join()
    assert outputs == [b"before child\ntest\n", b"test\n"]
    assert forks == ["before", "parent"]

    # Remapping fd 0 requires a temporary duplicate before replacing stdin.
    # A leaked duplicate keeps the pipe open even after the child closes it.
    def check_remapped_pipe(output):
        reader, writer = os.pipe()
        saved = os.dup(0)
        inheritable = os.get_inheritable(0)
        try:
            try:
                os.dup2(writer, 0)
                child = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        f"import os; os.close({output}); os.write({3 - output}, b'x'); os.read(0, 1)",
                    ],
                    stdin=subprocess.PIPE,
                    stdout=0 if output == 1 else subprocess.PIPE,
                    stderr=0 if output == 2 else subprocess.PIPE,
                    close_fds=False,
                )
            finally:
                os.dup2(saved, 0, inheritable=inheritable)
                os.close(saved)
                os.close(writer)

            with child:
                # The child stays alive until we close its stdin.
                ready = child.stderr if output == 1 else child.stdout
                assert ready.read(1) == b"x"
                os.set_blocking(reader, False)
                assert os.read(reader, 1) == b""
            assert child.returncode == 0
        finally:
            os.close(reader)

    check_remapped_pipe(1)
    check_remapped_pipe(2)

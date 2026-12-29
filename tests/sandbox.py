"""Real Helix sandbox: a fresh, loopback-only p4d, never the user's connection."""
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from contextlib import contextmanager

from perforce import HIDDEN, P4, Profile


@contextmanager
def sandbox():
    with tempfile.TemporaryDirectory(prefix='p4light-test-') as temp:
        base = Path(temp)
        db = base / 'db'
        db.mkdir()
        ws = base / 'workspace'
        ws.mkdir()
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = f'127.0.0.1:{sock.getsockname()[1]}'
        args = ['p4d', '-r', str(db), '-p', port, '-L', str(db/'server.log'), '-J', 'off', '-q']
        subprocess.run([*args, '-xi'], cwd=base, check=True, capture_output=True, creationflags=HIDDEN)
        server = subprocess.Popen(args, cwd=base, creationflags=HIDDEN, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError('p4d failed to start')
                try:
                    with socket.create_connection(('127.0.0.1', int(port.split(':')[1])), timeout=.1):
                        break
                except OSError:
                    time.sleep(.05)
            else:
                raise RuntimeError('p4d not listening')
            cfg = Profile(port, 'tester', 'sandbox', 'cp936', '//depot/测试', str(ws / '测试'))
            p = P4(cfg)
            p.run('client', '-i', form={'Client': cfg.client, 'Owner': cfg.user, 'Root': ws,
                                        'View0': '//depot/... //sandbox/...'})
            yield p.connect(), base
        finally:
            server.terminate()
            server.wait(timeout=10)

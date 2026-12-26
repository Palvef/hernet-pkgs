#!/usr/bin/env python3
"""Exercise client writes, asynchronous preread and snapshot recovery in isolation."""
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import tempfile
import time

modules = Path(os.environ.get('HA_MODULE_DIR', '/usr/lib/nginx/ha-modules/active'))


def wait_for(predicate, seconds=8):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(.03)
    raise AssertionError('timeout waiting for ' + str(predicate))


def request(port, uri):
    sock = socket.create_connection(('127.0.0.1', port), timeout=3)
    sock.sendall(b'GET ' + uri + b' HTTP/1.1\r\nHost: example.test\r\nConnection: close\r\n\r\n')
    return sock


def exercise(root, proc):
    log = root / 'access.log'
    state = root / 'state.json'
    wait_for((root / 'pid').exists)
    assert int((root / 'pid').read_text()) == proc.pid
    with request(18751, b'/ok') as sock:
        assert sock.recv(4096).startswith(b'HTTP/1.1 429 ')
    with request(18751, b'/reset') as sock:
        wait_for((root / 'ready').exists)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
    (root / 'send').touch()
    wait_for(lambda: '/reset ' in log.read_text())
    with request(18751, b'/filter') as sock:
        try:
            sock.recv(4096)
        except ConnectionResetError:
            pass
    wait_for(lambda: '/filter ' in log.read_text())
    statuses = dict(line.split() for line in log.read_text().splitlines())
    assert statuses == {'/ok': '429', '/reset': '499', '/filter': '500'}, statuses
    print('PASS: intact response, client reset and broken output filter stay distinct')

    # No client data will wake up core preread after the timer calls done().
    # A client completing its greeting still reaches the content handler.
    for mode in ('idle', 'data'):
        with socket.create_connection(('127.0.0.1', 18753), timeout=3) as sock:
            assert sock.recv(5, socket.MSG_WAITALL) == b'hello'
            if mode == 'data':
                sock.sendall(b'ready')
                assert sock.recv(8, socket.MSG_WAITALL) == b'accepted'
            else:
                assert sock.recv(64) == b''
    wait_for(lambda: (root / 'stream-access.log').read_text().splitlines() == ['408', '200'])
    print('PASS: async preread completes without another packet, data still proceeds normally')

    # Interrupt only the private worker, after it rendered the snapshot and
    # before it can open the temporary file. No production service is involved.
    fifo = root / 'state.json.tmp'
    os.mkfifo(fifo)
    with socket.create_connection(('127.0.0.1', 18752), timeout=3) as sock:
        assert sock.recv(128) == b'1'
    children = Path(f'/proc/{proc.pid}/task/{proc.pid}/children')
    worker, = map(int, children.read_text().split())
    # A blocked writer cannot serve the control request. This works on CI
    # runners where /proc/<pid>/wchan is restricted.
    time.sleep(1.3)
    with request(18751, b'/ok') as probe:
        probe.settimeout(.5)
        try:
            probe.recv(4096)
        except socket.timeout:
            pass
        else:
            raise AssertionError('snapshot writer did not block')
    assert proc.poll() is None and children.read_text().split() == [str(worker)]
    assert 'nginx: worker process' in Path(f'/proc/{worker}/cmdline').read_text()
    os.kill(worker, signal.SIGKILL)
    fifo.unlink()
    wait_for(lambda: children.read_text().strip() not in ('', str(worker)))
    wait_for(state.exists)
    assert json.loads(state.read_text())['bytes']['value'] == 1
    with socket.create_connection(('127.0.0.1', 18752), timeout=3) as sock:
        assert sock.recv(128) == b'2'
    wait_for(lambda: json.loads(state.read_text())['bytes']['value'] == 2)
    print('PASS: snapshot recovered after an interrupted write and saved the next update')


with tempfile.TemporaryDirectory(prefix='njs-response-state-') as temp:
    root = Path(temp)
    (root / 'http.js').write_text('function page(r){r.return(429,"slow down");} export default {page};')
    (root / 'stream.js').write_text('function bump(s){return ngx.shared.usage.incr("bytes",1,0);} export default {bump};')
    (root / 'wait.js').write_text('''function wait(s) {
        s.send("hello");
        const timer = setTimeout(() => s.done(408), 500);
        s.on("upstream", (data) => {
            if (data.length < 5) return;
            clearTimeout(timer);
            s.done();
        });
    }
    export default {wait};''')
    cfg = root / 'nginx.conf'
    cfg.write_text(''.join(f'load_module {modules}/{name}.so;\n' for name in (
        'ndk_http_module', 'ngx_http_lua_module', 'ngx_http_js_module', 'ngx_stream_js_module')) + f'''
user root;
worker_processes 1;
pid {root}/pid;
error_log {root}/error.log info;
events {{worker_connections 96;}}
http {{
    js_import test from {root}/http.js;
    log_format result '$uri $status';
    access_log {root}/access.log result;
    server {{
        listen 127.0.0.1:18751;
        location /ok {{ js_content test.page; }}
        location /reset {{
            rewrite_by_lua_block {{
                assert(io.open('{root}/ready', 'w')):close()
                for i = 1, 500 do
                    local f = io.open('{root}/send', 'r')
                    if f then f:close(); return end
                    ngx.sleep(0.01)
                end
                error('reset not received')
            }}
            js_content test.page;
        }}
        location /filter {{
            body_filter_by_lua_block {{ error('intentional filter error') }}
            js_content test.page;
        }}
    }}
}}
stream {{
    js_import counter from {root}/stream.js;
    js_import probe from {root}/wait.js;
    log_format result '$status';
    js_shared_dict_zone zone=usage:1m type=number timeout=1h state={root}/state.json;
    js_set $count counter.bump;
    server {{ listen 127.0.0.1:18752; return $count; }}
    server {{
        listen 127.0.0.1:18753;
        access_log {root}/stream-access.log result;
        preread_timeout 1h;
        js_preread probe.wait;
        return accepted;
    }}
}}
''')
    nginx = subprocess.Popen(['nginx', '-p', temp, '-c', str(cfg), '-g', 'daemon off;'])
    try:
        exercise(root, nginx)
    except Exception:
        for f in root.glob('*.log'):
            print(f.name, f.read_text()[-3000:])
        raise
    finally:
        if nginx.poll() is None:
            nginx.terminate()
            nginx.wait(timeout=10)

"""A small Jupyter kernel on the real libzmq (through ctypes), for tests of the IDE's own ZeroMQ client.
Its language: "print X" prints, "value X" is a result, "error X" fails, "input P" asks, "sleep N" sleeps (Stop interrupts it),
"html X" shows HTML. Usage: python3 fake_kernel.py CONNECTION_FILE"""
import ctypes
import ctypes.util
import datetime
import hashlib
import hmac
import json
import signal
import sys
import time
import uuid

z = ctypes.CDLL(ctypes.util.find_library('zmq') or 'libzmq.so.5')
z.zmq_ctx_new.restype = ctypes.c_void_p
z.zmq_socket.restype = ctypes.c_void_p
z.zmq_socket.argtypes = [ctypes.c_void_p, ctypes.c_int]
z.zmq_bind.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
z.zmq_send.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
z.zmq_recv.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
z.zmq_getsockopt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t)]
ROUTER, PUB, SNDMORE, RCVMORE, POLLIN = 6, 1, 2, 13, 1


class PollItem(ctypes.Structure):
    _fields_ = [('socket', ctypes.c_void_p), ('fd', ctypes.c_int), ('events', ctypes.c_short), ('revents', ctypes.c_short)]


conn = json.load(open(sys.argv[1]))
key = conn['key'].encode()
ctx = z.zmq_ctx_new()
socks = {}
for name, kind in (('shell', ROUTER), ('iopub', PUB), ('stdin', ROUTER), ('control', ROUTER)):
    s = z.zmq_socket(ctx, kind)
    assert z.zmq_bind(s, ('tcp://127.0.0.1:%d' % conn['%s_port' % name]).encode()) == 0
    socks[name] = s


def send(sock, frames):
    for i, f in enumerate(frames):
        z.zmq_send(sock, f, len(f), SNDMORE if i < len(frames) - 1 else 0)


def recv(sock):
    frames = []
    buf = ctypes.create_string_buffer(1 << 20)
    while True:
        n = z.zmq_recv(sock, buf, len(buf), 0)
        frames.append(buf.raw[:n])
        more = ctypes.c_int(0)
        size = ctypes.c_size_t(ctypes.sizeof(more))
        z.zmq_getsockopt(sock, RCVMORE, ctypes.byref(more), ctypes.byref(size))
        if not more.value:
            return frames


def sign(parts):
    h = hmac.new(key, digestmod=hashlib.sha256)
    for p in parts:
        h.update(p)
    return h.hexdigest().encode()


def message(kind, content, parent, idents=()):
    header = {'msg_id': uuid.uuid4().hex, 'msg_type': kind, 'session': 'k', 'username': 'k', 'version': '5.3',
              'date': datetime.datetime.now(datetime.timezone.utc).isoformat()}
    parts = [json.dumps(x).encode() for x in (header, parent, {}, content)]
    return list(idents) + [b'<IDS|MSG>', sign(parts)] + parts


def parse(frames):
    i = frames.index(b'<IDS|MSG>')
    parts = frames[i + 2:i + 6]
    assert frames[i + 1] == sign(parts), 'bad signature'
    return frames[:i], [json.loads(p) for p in parts]


def publish(kind, content, parent):
    send(socks['iopub'], message(kind, content, parent))


count = 0
interrupted = []
signal.signal(signal.SIGINT, lambda *a: interrupted.append(1))


def wait_input(idents, parent, prompt):
    send(socks['stdin'], message('input_request', {'prompt': prompt, 'password': False}, parent, idents))
    _, (h, p, m, c) = parse(recv(socks['stdin']))
    return c['value']


def execute(idents, header, content):
    global count
    count += 1
    ok = True
    for line in content['code'].split('\n'):
        word, _, rest = line.partition(' ')
        if word == 'print':
            publish('stream', {'name': 'stdout', 'text': rest + '\n'}, header)
        elif word == 'value':
            publish('execute_result', {'execution_count': count, 'data': {'text/plain': rest}, 'metadata': {}}, header)
        elif word == 'html':
            publish('display_data', {'data': {'text/plain': 'html', 'text/html': rest}, 'metadata': {}}, header)
        elif word == 'input':
            answer = wait_input(idents, header, rest + ' ')
            publish('stream', {'name': 'stdout', 'text': 'got %s\n' % answer}, header)
        elif word == 'sleep':
            end = time.time() + float(rest)
            while time.time() < end and not interrupted:
                time.sleep(0.02)
                poll_control()
            if interrupted:
                interrupted.clear()
                publish('error', {'ename': 'KeyboardInterrupt', 'evalue': '', 'traceback': ['KeyboardInterrupt']}, header)
                ok = False
                break
        elif word == 'error':
            publish('error', {'ename': 'FakeError', 'evalue': rest, 'traceback': ['FakeError: ' + rest]}, header)
            ok = False
            break
    return ok


def poll_control():
    item = (PollItem * 1)(PollItem(socks['control'], 0, POLLIN, 0))
    if z.zmq_poll(item, 1, 0) > 0:
        control(recv(socks['control']))


def control(frames):
    idents, (h, p, m, c) = parse(frames)
    if h['msg_type'] == 'interrupt_request':
        interrupted.append(1)
        send(socks['control'], message('interrupt_reply', {'status': 'ok'}, h, idents))
    elif h['msg_type'] == 'shutdown_request':
        send(socks['control'], message('shutdown_reply', {'status': 'ok', 'restart': False}, h, idents))
        sys.exit(0)


items = (PollItem * 2)(PollItem(socks['shell'], 0, POLLIN, 0), PollItem(socks['control'], 0, POLLIN, 0))
while True:
    if z.zmq_poll(items, 2, 1000) <= 0:
        continue
    if items[1].revents:
        control(recv(socks['control']))
    if items[0].revents:
        idents, (h, p, m, c) = parse(recv(socks['shell']))
        publish('status', {'execution_state': 'busy'}, h)
        if h['msg_type'] == 'kernel_info_request':
            send(socks['shell'], message('kernel_info_reply', {'status': 'ok', 'protocol_version': '5.3', 'implementation': 'fake',
                                                               'language_info': {'name': 'fakelang'}}, h, idents))
        elif h['msg_type'] == 'execute_request':
            ok = execute(idents, h, c)
            reply = {'status': 'ok', 'execution_count': count} if ok else {'status': 'error', 'execution_count': count, 'ename': 'x', 'evalue': '', 'traceback': []}
            send(socks['shell'], message('execute_reply', reply, h, idents))
        publish('status', {'execution_state': 'idle'}, h)

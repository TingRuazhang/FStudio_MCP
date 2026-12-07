"""Current-user named-pipe client (with keep-alive reuse) for the in-process FStudio add-in."""
import ctypes
import json
import os
from pathlib import Path
import queue
import threading
import time
import subprocess

_KERNEL32 = None
if os.name == 'nt':
    _KERNEL32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _KERNEL32.WaitNamedPipeW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    _KERNEL32.WaitNamedPipeW.restype = ctypes.c_int
    _KERNEL32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    _KERNEL32.OpenProcess.restype = ctypes.c_void_p
    _KERNEL32.CloseHandle.argtypes = [ctypes.c_void_p]
    _KERNEL32.CloseHandle.restype = ctypes.c_int

_RETRYABLE_READ_OPS = frozenset({
    'health', 'job', 'state', 'pages_list', 'drawing_snapshot', 'drawing_state',
    'drawing_tools', 'build_status', 'build_diagnostics', 'port_list', 'textlib_list',
    'label_list', 'macro_list', 'macro_get', 'alarm_list', 'page_sampling_list',
    'commands', 'output', 'inspect_object', 'read_member', 'read_members',
})


def _process_alive(pid):
    if _KERNEL32 is None:
        return False
    handle = _KERNEL32.OpenProcess(0x1000, False, int(pid))
    if handle:
        _KERNEL32.CloseHandle(handle)
        return True
    return False


def _open_pipe_stream(path):
    if _KERNEL32 is not None:
        deadline = time.monotonic() + 2
        while not _KERNEL32.WaitNamedPipeW(path, max(1, int((deadline - time.monotonic()) * 1000))):
            error = ctypes.get_last_error()
            if error not in (2, 121, 231) or time.monotonic() >= deadline:
                raise RuntimeError('Visible host pipe is unavailable; endpoint may be stale')
            time.sleep(.01)
    return open(path, 'r+b', buffering=8192)


class VisibleHost:
    def __init__(self, endpoint):
        self.endpoint = Path(endpoint)
        self._endpoint_cache_key = None
        self._endpoint_cache_data = None
        self._lock = threading.Lock()
        self._pipe_stream = None
        self._pipe_key = None
        self._worker_req = None
        self._worker_res = None
        self._worker = None

    def _read_endpoint(self):
        if not self.endpoint.is_file():
            self._endpoint_cache_key = None
            self._endpoint_cache_data = None
            return None
        stat = self.endpoint.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        if key != self._endpoint_cache_key:
            self._endpoint_cache_data = json.loads(self.endpoint.read_text(encoding='utf-8-sig'))
            self._endpoint_cache_key = key
        return self._endpoint_cache_data

    def _close_cached_pipe(self):
        stream = self._pipe_stream
        self._pipe_stream = None
        self._pipe_key = None
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass

    def _ensure_worker(self):
        if self._worker is not None and self._worker.is_alive():
            return
        req_q = queue.Queue()
        res_q = queue.Queue()
        self._worker_req = req_q
        self._worker_res = res_q

        def worker():
            while True:
                item = req_q.get()
                if item is None:
                    self._close_cached_pipe()
                    return
                path, key, payload_bytes, retry_after_send = item
                try:
                    res_q.put(('ok', self._roundtrip(path, key, payload_bytes, retry_after_send)))
                except Exception as exc:
                    res_q.put(('err', exc))

        t = threading.Thread(target=worker, daemon=True, name='visible-host-pipe')
        t.start()
        self._worker = t

    def _roundtrip(self, path, key, payload_bytes, retry_after_send):
        reused = self._pipe_stream is not None and self._pipe_key == key
        if not reused:
            self._close_cached_pipe()
            self._pipe_stream = _open_pipe_stream(path)
            self._pipe_key = key
        try:
            self._pipe_stream.write(payload_bytes)
            self._pipe_stream.flush()
        except OSError:
            self._close_cached_pipe()
            if not reused:
                raise
            # 缓存长连接在发送前已被服务端关闭：安全重建一条新连接重发一次。
            self._pipe_stream = _open_pipe_stream(path)
            self._pipe_key = key
            self._pipe_stream.write(payload_bytes)
            self._pipe_stream.flush()
        raw = self._pipe_stream.readline(8 * 1024 * 1024)
        if not raw:
            self._close_cached_pipe()
            if reused and retry_after_send:
                self._pipe_stream = _open_pipe_stream(path)
                self._pipe_key = key
                self._pipe_stream.write(payload_bytes)
                self._pipe_stream.flush()
                raw = self._pipe_stream.readline(8 * 1024 * 1024)
            if not raw:
                raise EOFError('Visible host pipe closed before sending a response')
        return json.loads(raw)

    def close(self):
        with self._lock:
            req_q = self._worker_req
            worker = self._worker
            self._worker = None
            self._worker_req = None
            self._worker_res = None
            if req_q is not None:
                req_q.put(None)
            if worker is not None:
                worker.join(timeout=1)
            self._close_cached_pipe()

    def start(self, bin_dir, wait_seconds=0):
        endpoint = self._read_endpoint()
        if endpoint is not None:
            try:
                return self.request('health')
            except RuntimeError:
                if _process_alive(endpoint['pid']):
                    if wait_seconds > 0:
                        ready = self._wait_until_ready(int(endpoint['pid']), wait_seconds)
                        if ready is not None:
                            return ready
                    raise RuntimeError('Recorded host process still exists but pipe is unavailable. Inspect it; no duplicate instance started')
        addin = self.endpoint.parent.parent / 'visible-addin'
        if not (addin / 'FStudioMcp.addin').is_file():
            raise RuntimeError('Build local host using install-visible-host.ps1 first')
        exe = Path(bin_dir) / 'FStudio.exe'
        if not exe.is_file():
            raise RuntimeError('FStudio executable missing')
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 4  # SW_SHOWNOACTIVATE: leave the user's current application focused.
        started_at = time.monotonic()
        process = subprocess.Popen([str(exe), '-addindir:' + str(addin.resolve())], cwd=str(bin_dir), startupinfo=startup, creationflags=subprocess.CREATE_NO_WINDOW)
        if wait_seconds and wait_seconds > 0:
            ready = self._wait_until_ready(process.pid, wait_seconds, process=process)
            if ready is not None:
                ready['status'] = 'ready'
                ready['visible'] = True
                ready['startup_elapsed_ms'] = round((time.monotonic() - started_at) * 1000, 1)
                return ready
        return {'status': 'starting', 'pid': process.pid, 'visible': True, 'instruction': 'Poll visible_state; do not start another instance while this process is alive'}

    def _wait_until_ready(self, expected_pid, wait_seconds, process=None):
        deadline = time.monotonic() + min(float(wait_seconds), 30.0)
        while time.monotonic() < deadline:
            if process is not None and process.poll() is not None:
                raise RuntimeError(f'FStudio exited early during startup (code {process.returncode})')
            endpoint = self._read_endpoint()
            if endpoint is not None and endpoint.get('pid') == expected_pid:
                try:
                    return self.request('health')
                except RuntimeError:
                    pass
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(0.25, remaining))
        return None

    def request(self, op, **args):
        with self._lock:
            endpoint = self._read_endpoint()
            if endpoint is None:
                self._close_cached_pipe()
                raise RuntimeError('Visible FStudio host is not running; launch with the local add-in')
            pipe_name = endpoint['pipe']
            if pipe_name != 'fstudio-mcp-' + str(endpoint['pid']):
                raise RuntimeError('Invalid host endpoint')
            path = '\\\\.\\pipe\\' + pipe_name
            key = (endpoint['pid'], pipe_name)
            payload_bytes = json.dumps(dict(args, op=op), ensure_ascii=False, allow_nan=False).encode('utf8') + b'\n'
            retry_after_send = op in _RETRYABLE_READ_OPS
            self._ensure_worker()
            self._worker_req.put((path, key, payload_bytes, retry_after_send))
            try:
                status, value = self._worker_res.get(timeout=10)
            except queue.Empty:
                # 阻塞工作线程可能仍卡在原生调用中，丢弃它以便下次恢复独立线程。
                self._worker = None
                self._worker_req = None
                self._worker_res = None
                self._pipe_stream = None
                self._pipe_key = None
                raise RuntimeError('Host response timed out; outcome is unknown. Inspect host state before retrying')
            if status == 'err':
                if isinstance(value, RuntimeError):
                    raise value
                raise RuntimeError(str(value) or 'Visible host pipe request failed')
            result = value
            if not result.get('ok'):
                raise RuntimeError(result.get('error', 'Host call failed'))
            return result['data']

    def wait_job(self, job_id, wait_seconds=0):
        """查询同一 job_id；若指定 wait_seconds > 0，则在预算内自适应退避等待终态。"""
        job = self.request('job', job_id=job_id)
        if not wait_seconds or wait_seconds <= 0:
            return job
        deadline = time.monotonic() + min(float(wait_seconds), 25.0)
        delay = .02
        while True:
            if job.get('status') in ('completed', 'failed'):
                return job
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return job
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, .2)
            job = self.request('job', job_id=job_id)

    def read(self, op, **args):
        """优先消费首次终态；原任务轮询以 5～50 ms 退避，观察期限不丢弃刚收到的结果。"""
        job = self.request(op, **args)
        deadline = time.monotonic() + 5
        delay = .005
        while True:
            if job['status'] == 'completed':
                return job['result']
            if job['status'] == 'failed':
                raise RuntimeError(job['error'])
            # 先消费刚收到的终态，再检查观察期限，避免边界时刻把成功误报超时。
            if time.monotonic() >= deadline:
                return job
            job = self.request('job', job_id=job['job_id'])
            if job['status'] not in ('completed', 'failed'):
                # 长任务逐步降低查询频率，且不让等待越过五秒观察预算；超时仍保留原任务身份。
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(min(delay, remaining))
                    delay = min(delay * 2, .05)

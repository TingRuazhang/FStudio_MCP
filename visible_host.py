"""Current-user named-pipe client (with keep-alive reuse) for the in-process FStudio add-in."""
import ctypes
import io
import json
import os
from pathlib import Path
import queue
import stat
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
    _KERNEL32.OpenThread.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    _KERNEL32.OpenThread.restype = ctypes.c_void_p
    _KERNEL32.CancelSynchronousIo.argtypes = [ctypes.c_void_p]
    _KERNEL32.CancelSynchronousIo.restype = ctypes.c_int
    _KERNEL32.CloseHandle.argtypes = [ctypes.c_void_p]
    _KERNEL32.CloseHandle.restype = ctypes.c_int

_RESPONSE_TIMEOUT = 10
_RETRYABLE_READ_OPS = frozenset({
    'health', 'job', 'state', 'session_summary', 'pages_list', 'drawing_snapshot', 'drawing_state',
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
    return _PipeStream(path)


class _PipeStream:
    """只缓冲读取。写失败时 close 不会再次刷新可能已发送的请求。"""
    def __init__(self, path):
        raw = open(path, 'r+b', buffering=0)
        reader = io.BufferedReader(raw, 8192)
        self.write = raw.write
        self.flush = raw.flush
        self.readline = reader.readline
        self.close = reader.close


class _PipeWorker(threading.Thread):
    """每个工作线程独占连接和队列。超时退出时不会碰到替代线程的连接。"""
    def __init__(self):
        super().__init__(daemon=True, name='visible-host-pipe')
        self.requests = queue.SimpleQueue()
        self.responses = queue.SimpleQueue()
        self.stopping = threading.Event()
        self._handle_lock = threading.Lock()
        self._io_thread = None
        self.stream = None
        self.key = None

    def stop(self):
        self.stopping.set()
        self.requests.put(None)
        self.responses.put(('err', RuntimeError('Host connection closed; outcome is unknown')))
        with self._handle_lock:
            if self._io_thread:
                _KERNEL32.CancelSynchronousIo(self._io_thread)

    def _drop_stream(self):
        stream = self.stream
        self.stream = self.key = None
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass

    def run(self):
        # 线程自己取得专属句柄，关闭时直接使用，避免按已复用的线程 ID 取消其他 I/O。
        if _KERNEL32:
            with self._handle_lock:
                self._io_thread = _KERNEL32.OpenThread(0x0001, False, threading.get_native_id())
        try:
            while True:
                item = self.requests.get()
                if item is None:
                    return
                try:
                    self.responses.put(('ok', self._roundtrip(*item)))
                except Exception as exc:
                    self._drop_stream()
                    self.responses.put(('err', exc))
        finally:
            with self._handle_lock:
                if self._io_thread:
                    _KERNEL32.CloseHandle(self._io_thread)
                    self._io_thread = None
            self._drop_stream()

    def _roundtrip(self, path, key, payload_bytes, retry_after_send):
        if self.key != key:
            self._drop_stream()
        while not self.stopping.is_set():
            reused = self.stream is not None
            if not reused:
                self.stream = _open_pipe_stream(path)
                self.key = key
                if self.stopping.is_set():
                    break
            try:
                try:
                    written = self.stream.write(payload_bytes)
                except BrokenPipeError as exc:
                    # 仅复用连接、首次写入即断开且没有发送字节时允许重发写请求。
                    if reused and not getattr(exc, 'characters_written', 0):
                        self._drop_stream()
                        continue
                    raise
                if written != len(payload_bytes):
                    raise OSError('Incomplete host request; outcome is unknown')
                self.stream.flush()
                if self.stopping.is_set():
                    break
                raw = self.stream.readline(8 * 1024 * 1024)
                if not raw:
                    raise EOFError('Visible host pipe closed before sending a response')
            except (OSError, EOFError):
                if not reused or not retry_after_send:
                    raise
                self._drop_stream()
                continue
            if not raw.endswith(b'\n'):
                raise RuntimeError('Truncated or oversized host response')
            result = json.loads(raw)
            if not isinstance(result, dict) or type(result.get('ok')) is not bool or (result['ok'] and 'data' not in result):
                raise RuntimeError('Invalid host response')
            return result
        raise RuntimeError('Host connection closed; outcome is unknown')


class VisibleHost:
    def __init__(self, endpoint):
        self.endpoint = Path(endpoint)
        self._endpoint_cache_key = None
        self._endpoint_cache_data = None
        self._lock = threading.Lock()
        self._worker_lock = threading.Lock()
        self._worker = None

    def _read_endpoint(self):
        try:
            info = self.endpoint.stat()
        except (FileNotFoundError, NotADirectoryError):
            info = None
        if info is None or not stat.S_ISREG(info.st_mode):
            self._endpoint_cache_key = None
            self._endpoint_cache_data = None
            return None
        key = (info.st_mtime_ns, info.st_size)
        if key != self._endpoint_cache_key:
            self._endpoint_cache_data = json.loads(self.endpoint.read_text(encoding='utf-8-sig'))
            self._endpoint_cache_key = key
        return self._endpoint_cache_data

    def close(self):
        # 等待响应的线程持有 _lock，关闭不能被它阻塞。仅工作线程会关闭自己的流。
        with self._worker_lock:
            worker, self._worker = self._worker, None
        if worker is not None:
            worker.stop()
            worker.join(timeout=.1)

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
                self.close()
                raise RuntimeError('Visible FStudio host is not running; launch with the local add-in')
            pipe_name = endpoint['pipe']
            if pipe_name != 'fstudio-mcp-' + str(endpoint['pid']):
                raise RuntimeError('Invalid host endpoint')
            path = '\\\\.\\pipe\\' + pipe_name
            key = (endpoint['pid'], pipe_name)
            payload_bytes = json.dumps(dict(args, op=op), ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf8') + b'\n'
            retry_after_send = op in _RETRYABLE_READ_OPS
            with self._worker_lock:
                if self._worker is None or not self._worker.is_alive():
                    self._worker = _PipeWorker()
                    self._worker.start()
                worker = self._worker
                worker.requests.put((path, key, payload_bytes, retry_after_send))
            try:
                status, value = worker.responses.get(timeout=_RESPONSE_TIMEOUT)
            except queue.Empty:
                self.close()
                raise RuntimeError('Host response timed out; outcome is unknown. Inspect host state before retrying') from None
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
        deadline = time.monotonic() + min(float(wait_seconds), 30.0)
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

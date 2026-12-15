"""模拟宿主管道，不启动 FStudio 或访问用户工程。"""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from visible_host import VisibleHost


def reply(value):
    return (json.dumps({'ok': True, 'data': value}) + '\r\n').encode()


def pipe(*responses):
    stream = Mock()
    stream.write.side_effect = len
    stream.readline.side_effect = responses
    return stream


class PipeLifecycleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.endpoint = Path(directory.name) / 'endpoint.json'
        self.set_endpoint(1234)
        self.host = VisibleHost(self.endpoint)
        self.open_pipe = self.enterContext(patch('visible_host._open_pipe_stream'))
        self.addCleanup(self.host.close)

    def set_endpoint(self, pid):
        self.endpoint.write_text(json.dumps({'pid': pid, 'pipe': f'fstudio-mcp-{pid}'}), encoding='utf8')

    def test_endpoint_cache_and_compact_utf8_payload(self):
        old, new = pipe(reply(1), reply(2)), pipe(reply(3))
        self.open_pipe.side_effect = [old, new]
        self.host.endpoint = Mock(wraps=self.endpoint)
        self.assertEqual(self.host.request('state'), 1)
        self.assertEqual(self.host.request('read_members', reads=[{'name': '中 文'}]), 2)
        self.assertEqual(self.host.endpoint.stat.call_count, 2)
        self.host.endpoint.is_file.assert_not_called()
        self.host.endpoint.read_text.assert_called_once()
        payload = old.write.call_args.args[0]
        self.assertEqual(payload, '{"reads":[{"name":"中 文"}],"op":"read_members"}\n'.encode())
        self.set_endpoint(12345)
        self.assertEqual(self.host.request('state'), 3)
        old.close.assert_called_once()
        self.endpoint.unlink()
        with self.assertRaisesRegex(RuntimeError, 'not running'):
            self.host.request('state')
        new.close.assert_called_once()

    def test_flush_failure_after_write_never_replays_save(self):
        old, new = pipe(reply(1)), pipe(reply(2))
        old.flush.side_effect = [None, BrokenPipeError('flush failed')]
        self.open_pipe.side_effect = [old, new]
        self.host.request('health')
        with self.assertRaisesRegex(RuntimeError, 'flush failed'):
            self.host.request('save_project')
        old.close.assert_called_once()
        self.assertEqual(old.write.call_count, 2)
        new.write.assert_not_called()
        self.assertEqual(self.host.request('state'), 2)

    def test_short_write_never_replays_save(self):
        old = pipe(reply(1))
        self.open_pipe.return_value = old
        self.host.request('health')
        old.write.side_effect = lambda _: 1
        with self.assertRaisesRegex(RuntimeError, 'Incomplete'):
            self.host.request('save_project')
        old.close.assert_called_once()
        self.open_pipe.assert_called_once()

    def test_readonly_reconnects_at_most_once_on_broken_connection(self):
        first = pipe(reply(1), BrokenPipeError('disconnected'))
        second = pipe(b'')
        self.open_pipe.side_effect = [first, second]
        self.host.request('health')
        with self.assertRaisesRegex(RuntimeError, 'pipe closed'):
            self.host.request('session_summary')
        self.assertEqual(self.open_pipe.call_count, 2)
        self.assertEqual(first.write.call_args, second.write.call_args)
        first.close.assert_called_once()
        second.close.assert_called_once()

    def test_invalid_framing_discards_stream_but_host_error_preserves_it(self):
        for bad in (b'{invalid}\n', b'{}', b'{"ok":true}\n'):
            with self.subTest(bad=bad):
                old = pipe(bad)
                new = pipe(b'{"ok":false,"error":"invalid argument"}\n', reply(2))
                self.open_pipe.side_effect = [old, new]
                with self.assertRaises(RuntimeError):
                    self.host.request('state')
                old.close.assert_called_once()
                with self.assertRaisesRegex(RuntimeError, 'invalid argument'):
                    self.host.request('state')
                self.assertEqual(self.host.request('state'), 2)
                self.host.close()
                new.close.assert_called_once()

    def test_late_timeout_response_cannot_close_or_pollute_replacement(self):
        old, new = pipe(reply(1)), pipe(reply(2), reply(3))
        self.open_pipe.side_effect = [old, new]
        self.host.request('health')
        previous = self.host._worker
        release = threading.Event()
        old.readline.side_effect = lambda _: reply(99) if release.wait(5) else b''
        try:
            with patch('visible_host._RESPONSE_TIMEOUT', .1):
                with self.assertRaisesRegex(RuntimeError, 'timed out'):
                    self.host.request('save_project')
            self.assertEqual(self.host.request('state'), 2)
        finally:
            release.set()
            previous.join(timeout=1)
        self.assertFalse(previous.is_alive())
        old.close.assert_called_once()
        new.close.assert_not_called()
        self.assertEqual(self.host.request('state'), 3)
        self.assertEqual(self.open_pipe.call_count, 2)

    def test_close_releases_waiter_even_when_transport_ignores_cancellation(self):
        entered, release = threading.Event(), threading.Event()
        blocked = pipe()
        self.open_pipe.return_value = blocked

        def delayed_read(_):
            entered.set()
            release.wait(5)
            return b''

        blocked.readline.side_effect = delayed_read
        errors = []

        def send():
            try:
                self.host.request('state')
            except RuntimeError as exc:
                errors.append(str(exc))

        request = threading.Thread(target=send)
        request.start()
        try:
            self.assertTrue(entered.wait(1))
            worker = self.host._worker
            closer = threading.Thread(target=self.host.close)
            closer.start()
            closer.join(timeout=1)
            request.join(timeout=1)
            self.assertFalse(closer.is_alive())
            self.assertFalse(request.is_alive())
            self.assertIn('connection closed', errors[0])
        finally:
            release.set()
            request.join(timeout=1)
        worker.join(timeout=1)
        self.assertFalse(worker.is_alive())
        blocked.close.assert_called_once()
        self.open_pipe.assert_called_once()

    def test_worker_cancels_only_its_own_io_handle(self):
        release = threading.Event()
        stream = pipe(reply(1))
        self.open_pipe.return_value = stream
        with patch('visible_host._KERNEL32') as kernel:
            handle = object()
            kernel.OpenThread.return_value = handle
            kernel.CancelSynchronousIo.side_effect = lambda _: release.set()
            self.host.request('health')
            worker = self.host._worker
            stream.readline.side_effect = lambda _: b'' if release.wait(5) else reply(2)
            try:
                with patch('visible_host._RESPONSE_TIMEOUT', .1):
                    with self.assertRaisesRegex(RuntimeError, 'timed out'):
                        self.host.request('session_summary')
            finally:
                release.set()
                self.host.close()
                worker.join(timeout=1)
            self.assertFalse(worker.is_alive())
            kernel.OpenThread.assert_called_once_with(1, False, worker.native_id)
            kernel.CancelSynchronousIo.assert_called_once_with(handle)
            kernel.CloseHandle.assert_called_once_with(handle)
            self.open_pipe.assert_called_once()


if __name__ == '__main__':
    unittest.main()

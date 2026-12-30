from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from src import recording as r


class RecordingTests(unittest.TestCase):
    def test_fragmentation(self):
        for newline in (b"\n", b"\r", b"\r\n"):
            first = newline.join([b": comment", b"event: sample", b'id: 0',
                                  b'data: {"type":"sample",', 'data: "n":"é😀"}'.encode(), b"", b""])
            data = b"\xef\xbb\xbf" + first + b"data: {}" + newline * 2
            expected = r.parse([data])
            for i in range(len(data) + 1):
                self.assertEqual(r.parse([data[:i], data[i:]]), expected)
            self.assertEqual(len(expected.events), 2)
            event = expected.events[0]
            self.assertEqual(event.value["n"], "é😀")
            self.assertEqual(data[event.start:event.end], first)
            self.assertIsNone(expected.tail)

    def test_unfinished_event(self):
        for suffix in (b"", b"\n", b"\r\n"):
            raw = b"data: {}\n\ndata: {}" + suffix
            recording = r.parse([raw])
            self.assertEqual(len(recording.events), 1)
            self.assertEqual(recording.tail, {"start": 10, "end": len(raw)})
        self.assertFalse(r.parse([b": comment\n\n"]).events)

    def test_bad_input(self):
        for data in (b'data: {\n\n', b'data: \xff\n\n', b'data: {"x":1,"x":2}\n\n',
                     b'data: null\n\n', b'event: a\ndata: {"type":"b"}\n\n',
                     b'data: {"x":NaN}\n\n', b'data: {"x":"\\ud800"}\n\n'):
            with self.assertRaises(r.InputError):
                r.parse([data])

    def test_limits(self):
        raw = b'data: {"x":[[1]]}\n\n'
        for key in ("MAX_BYTES", "MAX_EVENT", "MAX_EVENTS", "MAX_NODES", "MAX_DEPTH", "SECONDS"):
            with self.subTest(key=key), patch.object(r, key, -1 if key == "SECONDS" else 1):
                with self.assertRaises(r.InputError):
                    r.parse([raw, raw])
        with patch.object(r, "MAX_EVENT", 4), self.assertRaises(r.InputError):
            r.parse([b"data: "])
        with patch.object(r, "MAX_NODES", 2), self.assertRaises(r.InputError):
            r.document(b'{"x":[1]}')

    def test_node_guard_precedes_decoding(self):
        with patch.object(r, "MAX_NODES", 2), patch.object(r.jsonutil, "loads") as loads:
            with self.assertRaisesRegex(r.InputError, "node limit"):
                r.decode(b"[0,1,2,3]")
            loads.assert_not_called()

    def test_source_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "data"
            path.write_bytes(b"012345")
            self.assertEqual(r.read_input(str(path)), path.read_bytes())
            with patch.object(r, "MAX_BYTES", 5), self.assertRaises(r.InputError):
                r.read_input(str(path))
            with self.assertRaisesRegex(r.InputError, "regular file"):
                r.read_input(folder)
            with self.assertRaisesRegex(r.InputError, "Cannot read the input"):
                r.read_input(str(path) + ".missing")
            with patch.object(Path, "stat") as probe:
                for invalid in ("https://example.invalid", "//host/input", r"\\host\input"):
                    with self.assertRaisesRegex(r.InputError, "Expected a local file"):
                        r.read_input(invalid)
                probe.assert_not_called()
        with patch.object(r, "SECONDS", .01), patch.object(r.os, "read", side_effect=lambda *a: time.sleep(.08)):
            with self.assertRaisesRegex(r.InputError, "deadline"):
                r.read_input("-")

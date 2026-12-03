"""Write on-demand Orbit captures without doing file I/O on the decoder thread."""
from datetime import datetime, timezone
from fcntl import LOCK_EX, LOCK_NB, flock
import os
from queue import Queue
import struct
from tempfile import NamedTemporaryFile
import threading

from .orbit_pcapng import capture_header, frame_blocks


QUEUE_LIMIT = 2048


def complete_block_end(handle, offset, size, kind, minimum):
    handle.seek(offset)
    header = handle.read(8)
    if len(header) != 8:
        return None
    block_kind, length = struct.unpack("<II", header)
    end = offset + length
    if block_kind != kind or length < minimum or length % 4 or end > size:
        return None
    handle.seek(end - 4)
    return end if handle.read(4) == header[4:] else None


def recover_recording(path):
    # The recorder writes one little-endian section, three fixed interfaces,
    # then enhanced packet blocks. A crash may cut off the last block.
    with path.open("r+b") as handle:
        flock(handle, LOCK_EX | LOCK_NB)
        size = handle.seek(0, os.SEEK_END)
        section = complete_block_end(handle, 0, size, 0x0A0D0D0A, 28)
        if section is None:
            return
        handle.seek(8)
        if handle.read(4) != struct.pack("<I", 0x1A2B3C4D):
            return
        interfaces = capture_header()[28:]
        handle.seek(section)
        if handle.read(len(interfaces)) != interfaces:
            return
        end = handle.tell()
        while next_end := complete_block_end(handle, end, size, 6, 32):
            end = next_end
        handle.truncate(end)
        os.fsync(handle.fileno())
        path.rename(path.with_suffix(".recovered.pcapng"))


class OrbitRecording:
    def __init__(self, directory):
        self.directory = directory
        self.lock = threading.Lock()
        for path in directory.glob("orbit-*.part"):
            if not path.is_symlink() and path.is_file() and not path.with_suffix(".recovered.pcapng").exists():
                try:
                    recover_recording(path)
                except OSError:
                    continue  # Keep inaccessible partial files for a later restart.
        self.saved = max((path for path in directory.glob("orbit-*.pcapng")
                          if not path.is_symlink() and path.is_file()), default=None)
        self.status = "saved" if self.saved else "idle"
        self.records = None
        self.counts = None
        self.saved_counts = None
        self.error = None
        self.worker = None
        self.queue = None

    def snapshot(self):
        with self.lock:
            return {"status": self.status, "records": self.records,
                    "channels": [{"frequency_hz": frequency, "records": count}
                                 for frequency, count in (self.counts or {}).items()],
                    "filename": self.saved.name if self.saved else None, "error": self.error}

    def saved_path(self):
        with self.lock:
            return self.saved

    def start(self, frequency_hz, frequencies=()):
        with self.lock:
            if self.status in ("recording", "stopping"):
                raise ValueError("An Orbit capture is already running or finishing.")
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            self.queue = Queue(maxsize=QUEUE_LIMIT + 1)
            self.status, self.records, self.error = "recording", 0, None
            self.counts = dict.fromkeys(sorted(set(frequencies or (frequency_hz,))), 0)
            self.worker = threading.Thread(target=self._write, args=(f"orbit-{timestamp}-{frequency_hz}-", tuple(self.counts)),
                                           name="orbit-capture", daemon=True)
            self.worker.start()

    def append(self, frame):
        with self.lock:
            if self.status != "recording" or frame.get("frequency_hz") not in self.counts:
                return
            if self.queue.qsize() >= QUEUE_LIMIT:
                self.error = "Capture stopped because the disk writer fell behind. The saved capture is partial."
                self._stop_locked()
                return
            self.queue.put_nowait(frame)

    def stop(self, wait=False):
        with self.lock:
            if self.status == "recording":
                self._stop_locked()
            worker = self.worker
        if wait and worker is not None:
            worker.join()

    def _stop_locked(self):
        self.status = "stopping"
        self.queue.put_nowait(None)  # The queue reserves one slot for the stop marker.

    def _write(self, prefix, frequencies):
        temporary = saved = None
        failure = None
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.directory, prefix=prefix, suffix=".part", delete=False) as output:
                temporary = self.directory / os.path.basename(output.name)
                flock(output, LOCK_EX)
                output.write(capture_header(frequencies))
                while (frame := self.queue.get()) is not None:
                    encoded = frame_blocks(frame)
                    if not encoded:
                        continue
                    output.write(encoded)
                    with self.lock:
                        self.records += 1
                        self.counts[frame["frequency_hz"]] += 1
                output.flush()
                os.fsync(output.fileno())
                saved = temporary.with_suffix(".pcapng")
                temporary.replace(saved)
        except Exception as error:
            saved = None
            failure = f"Could not save the Orbit capture ({error})."
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        finally:
            with self.lock:
                if saved is not None:
                    self.saved = saved
                    self.saved_counts = self.counts
                else:
                    self.counts = self.saved_counts
                    self.records = sum(self.counts.values()) if self.counts is not None else None
                self.error = failure or self.error
                self.status = "error" if self.error else "saved"
                self.worker = None
                self.queue = None

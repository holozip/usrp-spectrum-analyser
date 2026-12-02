"""Demodulate pager FM and decode POCSAG and FLEX with multimon-ng."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import numpy as np

from .dsp import FmDiscriminator, lowpass_resampler


PAGING_RATE = 22_050
PAGING_SETUP = "Run make paging-setup and restart the receiver to enable POCSAG and FLEX."
POCSAG_RATES = {"POCSAG512": 512, "POCSAG1200": 1200, "POCSAG2400": 2400}
MAX_OUTPUT_BYTES = 65_536


class PagerDemodulator:
    def __init__(self, rate):
        self.discriminator = FmDiscriminator(rate, 7_500)
        self.output = lowpass_resampler(rate, PAGING_RATE, 8_500, 4_000, np.float32)

    def process(self, samples):
        # Keep DC and the relative FSK levels for the paging decoder.
        return self.output.process(self.discriminator.process(samples))


def find_multimon(local_binary):
    if os.name != "posix":
        return None
    for executable in (shutil.which(local_binary), shutil.which("multimon-ng")):
        if executable is None:
            continue
        try:
            help_text = subprocess.run([executable, "-h"], stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, timeout=2).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        version = re.search(rb"(?m)^multimon-ng (\d+)\.(\d+)\.(\d+)", help_text)
        # 1.6.1 includes fixes for malformed FLEX input.
        if version and tuple(map(int, version.groups())) >= (1, 6, 1) and b"FLEX_NEXT" in help_text:
            return str(Path(executable).resolve())
    return None


def parse_page(line):
    try:
        record = json.loads(line.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    if not isinstance(record, dict):
        return None
    demodulator = record.get("demod_name", "")
    if isinstance(demodulator, str) and demodulator in POCSAG_RATES:
        address = record.get("address")
        function = record.get("function")
        for kind in ("alpha", "numeric", "skyper"):
            if kind in record:
                text = record[kind]
                break
        else:
            kind, text = "tone_only", ""
        page = {"protocol": "POCSAG", "baud": POCSAG_RATES[demodulator], "function": function}
    else:
        address = record.get("capcode")
        baud = record.get("baud")
        kind = record.get("msg_type")
        text = record.get("message", "")
        if type(baud) is not int or not isinstance(kind, str):
            return None
        page = {"protocol": "FLEX", "baud": baud}
    if type(address) is not int or address < 0 or not isinstance(text, str):
        return None
    return {**page, "address": address, "kind": kind, "text": text}


class PagingDecoder:
    """Exchange PCM and JSON with multimon-ng without blocking the channel worker."""

    def __init__(self, executable):
        import pty

        command = [executable, "--json", "-t", "raw"]
        for demodulator in (*POCSAG_RATES, "FLEX_NEXT"):
            command.extend(("-a", demodulator))
        # FLEX_NEXT writes its JSON without flushing. A terminal keeps stdout line-buffered.
        output, terminal = pty.openpty()
        try:
            with os.fdopen(terminal, "wb", buffering=0) as stdout:
                self.child = subprocess.Popen([*command, "-"], stdin=subprocess.PIPE, stdout=stdout,
                                              stderr=subprocess.DEVNULL, bufsize=0)
        except OSError:
            os.close(output)
            raise
        self.output = output
        self.pending = b""
        os.set_blocking(self.child.stdin.fileno(), False)
        os.set_blocking(self.output, False)

    def feed(self, samples):
        pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes()
        if not pcm:
            return
        try:
            # Each channel block is about 882 bytes, below Linux PIPE_BUF.
            written = os.write(self.child.stdin.fileno(), pcm)
        except BrokenPipeError as error:
            raise RuntimeError("multimon-ng stopped unexpectedly.") from error
        except BlockingIOError as error:
            raise RuntimeError("multimon-ng could not keep up with the paging stream.") from error
        if written != len(pcm):
            raise RuntimeError("multimon-ng received an incomplete paging audio block.")

    def read(self):
        try:
            chunk = os.read(self.output, MAX_OUTPUT_BYTES)
        except BlockingIOError:
            return ()
        except OSError as error:
            raise RuntimeError("multimon-ng stopped unexpectedly.") from error
        if not chunk:
            raise RuntimeError("multimon-ng stopped unexpectedly.")
        *lines, self.pending = (self.pending + chunk).split(b"\n")
        if len(self.pending) > MAX_OUTPUT_BYTES:
            raise RuntimeError("multimon-ng returned an oversized paging record.")
        return [page for line in lines if (page := parse_page(line)) is not None]

    def close(self):
        self.child.stdin.close()
        os.close(self.output)
        try:
            self.child.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait()

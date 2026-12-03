"""Receive a Mode I ensemble and render one selected audio component."""
import numpy as np

from ..dsp import signal
from .audio import AacDecoder, Mp2Decoder, StereoPcm, Superframes, aac_config, available_codecs
from .coding import BRANCH_SIGNS, TimeDeinterleaver, njit, viterbi
from .fic import Ensemble
from .pad import Mp2Pad, NowPlaying, aac_pad
from .spi import SpiChannel

if signal is not None and njit is not None:
    from .ofdm import FRAME, ModeOne


def available():
    return signal is not None and njit is not None


def warmup():
    viterbi(np.zeros((7, 4), dtype=np.float32), BRANCH_SIGNS)


class DabReceiver:
    def __init__(self):
        self.rf = ModeOne()
        self.ensemble = Ensemble()
        self.codecs = available_codecs()
        self.selected = None
        self.locked = False
        self.bad_frames = 0
        self.component = None
        self.interleaver = None
        self.superframes = None
        self.codec = None
        self.config = None
        self.pcm = None
        self.audio_locked = False
        self.audio_misses = 0
        self.ensemble_id = None
        self.spi = {}
        self.now_playing = NowPlaying()
        self.mp2_pad = None

    def close(self):
        for decoder in (self.codec, self.superframes):
            if decoder:
                decoder.close()
        self.codec = self.superframes = self.config = None
        self.component = self.interleaver = None
        self.audio_locked = False
        self.audio_misses = 0
        self.now_playing = NowPlaying()
        self.mp2_pad = None

    def select(self, selected):
        if selected != self.selected:
            self.close()
            self.selected = selected

    def tune_component(self):
        station = next((station for station in self.ensemble.stations() if station["id"] == self.selected), None)
        subchannel = self.ensemble.subchannels[station["subchannel"]] if station else None
        component = (station["id"], station["codec"], subchannel) if station and self.codecs[station["codec"]] else None
        if component == self.component:
            return False
        self.close()
        self.component = component
        if component:
            self.interleaver = TimeDeinterleaver(subchannel.size * 64)
            self.pcm = StereoPcm()
            if station["codec"] == "dab+":
                self.superframes = Superframes(subchannel.bitrate)
            else:
                self.codec = Mp2Decoder()
                self.mp2_pad = Mp2Pad(subchannel.bitrate)
        return True

    def process(self, samples):
        output = bytearray()
        for symbols in self.rf.push(samples):
            if self.rf.discontinuity:
                self.unlock()
                output.clear()
            if self.ensemble.read(symbols[:3]):
                if self.ensemble_id is not None and self.ensemble.id != self.ensemble_id:
                    self.close()
                    self.spi.clear()
                    output.clear()
                self.ensemble_id = self.ensemble.id
                self.locked = True
                self.bad_frames = 0
            else:
                self.bad_frames += 1
                if not self.locked or self.bad_frames >= 3:
                    self.unlock()
                    output.clear()
                    continue
            if self.tune_component():
                output.clear()
            spi_channels = dict(list(self.ensemble.spi_channels().items())[:4])
            self.spi = {key: self.spi[key] if key in self.spi and self.spi[key].tune == tune
                        else SpiChannel(tune, key[1]) for key, tune in spi_channels.items()}
            cifs = symbols[3:].reshape(4, 864 * 64)
            for decoder in self.spi.values():
                for cif in cifs:
                    decoder.push(cif)
            if self.component:
                previous_size = len(output)
                _, _, subchannel = self.component
                for cif in cifs:
                    start = subchannel.start * 64
                    soft = self.interleaver.push(cif[start:start + subchannel.size * 64])
                    if soft is not None:
                        for pcm, rate in self.audio(subchannel.decode(soft)):
                            output.extend(self.pcm.convert(pcm, rate))
                if len(output) == previous_size:
                    self.audio_misses += 1
                    if self.audio_misses >= 8:
                        self.audio_locked = False
                else:
                    self.audio_misses = 0
                    self.audio_locked = True
        if self.locked and self.rf.samples_without_frame > 3 * FRAME:
            self.unlock()
            output.clear()
        return bytes(output)

    def unlock(self):
        self.locked = False
        self.ensemble = Ensemble()
        self.ensemble_id = None
        self.bad_frames = 0
        self.spi.clear()
        self.close()

    def station_logo(self):
        bearer = self.ensemble.station_bearer(self.selected)
        if self.locked and bearer:
            for station in self.spi.values():
                logo = station.carousel.logo(bearer)
                if logo:
                    return logo

    def audio(self, frame):
        if not self.superframes:
            for pad in self.mp2_pad.push(frame):
                self.now_playing.push(pad)
            yield from self.codec.push(frame)
            return
        decoded = self.superframes.push(frame)
        if decoded is None:
            return
        config, units = decoded
        if config != self.config:
            if self.codec:
                self.codec.close()
            self.codec = AacDecoder(aac_config(*config))
            self.config = config
        for unit in units:
            if unit is None:
                self.now_playing.gap()
            else:
                self.now_playing.push(aac_pad(unit))
            result = self.codec.push(unit)
            if result is not None:
                yield result

    def snapshot(self):
        return {"locked": self.locked, "ensemble": self.ensemble.name, "ensemble_id": self.ensemble.id,
                "stations": self.ensemble.stations(), "frequency_offset_hz": self.rf.frequency_offset if self.locked else None,
                "valid_fibs": self.ensemble.valid_fibs, "selected": self.selected, "audio_locked": self.audio_locked,
                "codecs": self.codecs, "now_playing": self.now_playing.snapshot() if self.component else None}

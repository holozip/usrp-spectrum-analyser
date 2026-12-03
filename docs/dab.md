# Native DAB receiver

The DAB channel reuses the receiver's complex channel filter at 2.048 MS/s.
The decoder finds the Mode I null and phase-reference symbols, estimates
carrier offset, then soft-demaps differential OFDM. The Fast Information
Channel provides CRC-verified service information independently of playback.
The selected Main Service Channel component is time-deinterleaved,
Viterbi-decoded with its signalled UEP or EEP profile, and descrambled.
DAB+ additionally recovers Reed–Solomon columns and checks the superframe
and access-unit CRCs. Generic MP2 and AAC libraries decode the resulting audio;
no external SDR application or second hardware client is involved.

The receiver also reads Programme Associated Data before audio decoding:
from the tail of each MP2 frame and from the leading AAC data stream element
of each CRC-verified DAB+ access unit. The Now Playing panel uses broadcast
DL Plus title and artist tags, with the CRC-verified Dynamic Label as fallback.
Tag offsets are interpreted as characters, not bytes. Text is cleared between
stations, and the dashboard does not infer tags from unstructured text.

For broadcast station logos, FIG 0/13 and packet component signalling locate
the SPI subchannel. CRC-verified packet groups populate a bounded, uncompressed
MOT directory carousel. Binary SPI Service Information links a station's
ensemble, service and component IDs to the exact MOT ContentName of its logo.
PNG and JPEG logos are drawn alongside Now Playing as soon as both the mapping
and image arrive. The receiver never fetches a broadcast URL. The cache lasts
for the current RF channel; changing stations does not discard it. This handles
packet-mode SPI station graphics, not timed X-PAD slideshows.

Specifications: [ETSI EN 300 401](https://www.etsi.org/deliver/etsi_en/300400_300499/300401/02.01.01_60/en_300401v020101p.pdf)
and [ETSI TS 102 563](https://www.etsi.org/deliver/etsi_TS/102500_102599/102563/02.01.01_60/ts_102563v020101p.pdf).
See also [ETSI TS 103 466](https://www.etsi.org/deliver/etsi_ts/103400_103499/103466/01.02.01_60/ts_103466v010201p.pdf)
for MP2 PAD framing and [ETSI TS 102 980](https://www.etsi.org/deliver/etsi_TS/102900_102999/102980/02.01.02_60/ts_102980v020102p.pdf)
for DL Plus.
Logo transport and matching follow [ETSI EN 301 234](https://www.etsi.org/deliver/etsi_EN/301200_301299/301234/02.01.01_60/en_301234v020101p.pdf)
and [ETSI TS 102 371](https://www.etsi.org/deliver/etsi_ts/102300_102399/102371/03.03.01_60/ts_102371v030301p.pdf).

Run `python3 -m unittest src.spectrum.backend.tests.test_dab -v` for the
deterministic receiver tests. For independent offline verification, generate
Mode I IQ using ODR-DabMux and ODR-DabMod with a 48 kHz MP2 component and a
DAB+ component (a `.dabp` file from ODR-AudioEnc, using different test tones).
Configure DabMod's output as `complexf_normalised` at 2.048 MS/s and feed the
complex samples to `DabReceiver.process()` in successive chunks. Check the
service labels and select each station ID in turn. The return value is
interleaved little-endian stereo PCM at 48 kHz; the spectral peaks should
match the original tones.

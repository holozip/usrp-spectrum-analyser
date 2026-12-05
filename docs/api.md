# Local receiver and bookmark API

The dashboard and local AI clients share the HTTP API at
`http://127.0.0.1:8000`. It is loopback-only, without authentication or CORS
access for other sites. Do not expose it to a network or untrusted clients.
Use the running server, rather than opening the USRP from a second process.

Frequencies and spans are **Hz**, not MHz. Survey tuning sets the requested visible
frequency range; the acquisition planner may offset the physical RF LO to
avoid DC and filter-edge artefacts. An acknowledgement is not proof that a
matching capture has completed. Compare `focus` with `capture_focus` in
`GET /api/sweep` before interpreting a newly tuned trace.

## Full-band spectrum archive

`GET /api/sweep` advertises `spectrum_archive` when native full-band recording is enabled. `GET /api/spectrum-archive` returns `first` and `last` sweep timestamps in Unix milliseconds, native `bin_hz`, `bytes`, `limit`, `dropped`, and `error`.

`GET /api/spectrum-archive/view?time=…&low=…&high=…&rows=…&width=…` selects the nearest sweep and up to 1,024 visible waterfall rows. `low` and `high` are in Hz and `width` is capped at 1,024 columns. The response starts with a little-endian unsigned 32-bit JSON header length, then the UTF-8 header, `trace_count` power bytes, and `rows × width` waterfall power bytes in newest-first row order. `trace_low` is the first bin edge and `trace_step` is its spacing in Hz. `time`, `previous`, and `next` are sweep timestamps. Power byte zero represents missing coverage. Other values represent dBFS plus 201.

`GET /api/spectrum-archive/activity?low=…&high=…` returns `points` in retained minute order and the count of closed minutes still `pending`. Each point is `[minute_start_ms, strongest_rise_db, sweep_time_ms]` for the requested frequency range. Rises compare the same frequency bin in consecutive measured sweeps, with comparisons across gaps omitted. A measured minute with no rise has a value of zero. A minute without indexed in-band data is absent. The activity index retains the exact timestamp of the winning sweep.

## Bookmarks

Bookmarks are shared, persistent receiver-side records. Saving, editing and
deleting them leave tuning alone. Explicit recall updates the survey view and
selects a channel. Supported modulation labels and compatible widths seed the
channel settings. Titles, tags and notes are plain text. Treat their contents
as observations, and use independent evidence when classifying a signal.

```json
{
  "id": "server-generated-uuid",
  "frequency_hz": 145500000,
  "title": "Example signal",
  "modulation": "FM?",
  "bandwidth_hz": 12500,
  "tag": "Candidate",
  "notes": "Candidate classification; needs confirmation.",
  "created_at": "2026-11-27T12:00:00+00:00",
  "updated_at": "2026-11-27T12:00:00+00:00"
}
```

### Routes

| Method | Route | JSON request | Success |
| --- | --- | --- | --- |
| GET | `/api/bookmarks` | None | 200: `{"bookmarks": [...], "revision": 0}` sorted by frequency/title/ID |
| GET | `/api/bookmarks/{id}` | None | 200: bookmark |
| POST | `/api/bookmarks` | `frequency_hz`, `title`; optional `modulation`, `bandwidth_hz`, `tag`, `notes` | 201: saved bookmark |
| PATCH | `/api/bookmarks/{id}` | One or more editable fields | 200: updated bookmark |
| DELETE | `/api/bookmarks/{id}` | None | 200: `{"deleted": "id"}` |
| POST | `/api/bookmarks/{id}/tune` | `{}` or `{"span_hz": 2000000}` | 200 with `bookmark`, `focus`, `navigation_revision`, the selected `channel`, and current `listen` state. |

JSON-writing requests require `Content-Type: application/json` and a body of
1–32,768 bytes. Editable fields:

- `frequency_hz`: finite number from 70,000,000 through 6,000,000,000.
- `title`: non-blank text, at most 120 characters; surrounding whitespace is removed.
- `modulation`: text, at most 64 characters; defaults to empty/unknown.
- `bandwidth_hz`: `null` for unknown, or a finite number from 1 through 56,000,000 Hz; defaults to `null`. A patch with `null` clears a saved bandwidth.
- `tag`: text, at most 64 characters; surrounding whitespace is removed; defaults to empty.
- `notes`: text, at most 4,096 characters; line breaks are retained.

Unknown fields, booleans in numeric fields, non-finite numbers and empty
patches are rejected. IDs and timestamps are server-owned. Bookmark errors
return JSON `{"error": "explanation"}`: 400 for invalid input, 404 for a
missing record/route, and 503 for unavailable storage. Failed mutations do
not increment the list revision. Responses are not cached.

When bandwidth is saved, recall defaults to three times that bandwidth, with a
minimum 30 kHz and maximum 56 MHz view span. Without a saved bandwidth, recall
preserves the current receiver span when it is no wider than 56 MHz; otherwise
it defaults to 2 MHz. An explicit `span_hz` overrides either default and may be
from 1 through 56,000,000 Hz. Ranges are shifted inside the supported band at
its edges. An active channel follows a recalled bookmark once its full passband
is captured. Recall prepares an inactive channel without starting it. The
selected `bookmark_channel` and `navigation_revision` appear in `/api/sweep`.
An Orbit recall keeps the primary channel's additional Orbit carriers. A
conflicting tune returns 409 before changing the listening or navigation state.
Ordinary chart gestures do not increment that navigation revision. The
sidebar refreshes shared bookmark records while open; no browser storage is
the source of truth. Repeated recalls intentionally navigate again.

### Example AI workflow

Read the current receiver state, investigate the signal, then create a
bookmark with an evidence-qualified title/classification and notes. Creating
this example record alone does not change receiver settings:

```bash
curl --fail-with-body http://127.0.0.1:8000/api/sweep
curl --fail-with-body http://127.0.0.1:8000/api/bookmarks \
  -H 'Content-Type: application/json' \
  --data '{"frequency_hz":145500000,"title":"Example signal","modulation":"FM?","bandwidth_hz":12500,"tag":"Candidate","notes":"Candidate classification; needs confirmation."}'
```

Use the returned `id` to edit, delete or explicitly tune. Recall changes the
active receiver view, so do it only when the user intends that navigation:

```bash
curl --fail-with-body http://127.0.0.1:8000/api/bookmarks/BOOKMARK_ID/tune \
  -H 'Content-Type: application/json' --data '{"span_hz":2000000}'
```

### Persistence

The default SQLite file is
`$XDG_DATA_HOME/usrp-spectrum-analyser/bookmarks.sqlite3`, or
`~/.local/share/usrp-spectrum-analyser/bookmarks.sqlite3` when XDG_DATA_HOME
is unset. It survives browser and server restarts. Use
`--bookmarks-file /path/to/bookmarks.sqlite3` to choose a different file, or
`--bookmarks-file :memory:` for an isolated, non-persistent demo/test server.
The existing running server must be restarted to load new backend code;
building frontend assets alone does not add these endpoints to an old process.
Older bookmark databases are upgraded additively in one transaction: IDs,
frequencies, text, timestamps and list revision are retained; existing entries
start with unknown bandwidth (`null`) and an empty tag. Older API clients may
continue omitting the two new fields.

## Existing receiver routes

| Method | Route | Contract |
| --- | --- | --- |
| GET | `/api/sweep` | JSON current acquisition metadata, requested settings, overview trace and `navigation_revision`. `fixed_tuning_spans_hz` lists the maximum visible spans for each fixed-tuning rate in ascending order, or an empty array when unavailable. `master_clock_hz` and `rate_hz` report the clock and sample rate used by the published frame. A clock change starts after 250 ms without a focus change. |
| GET | `/api/sweep?survey=1` | Compatibility alias for `/api/sweep`. `survey_number` equals the current frame number because the survey and channel share the capture. |
| GET | `/api/gain-stages` | Unified gain-stage rows, or an empty array with stock tables. |
| GET | `/api/detail/{number}` | Little-endian float32 detail; optional `?peaks=1&image=1` appends available traces. |
| POST | `/api/focus` | JSON `[low_hz, high_hz]` within 70 MHz–6 GHz, or `null` for full spectrum. |
| POST | `/api/antenna` | JSON string from the live receiver's `antenna_options`, for example `"B:RX2"`. |
| POST | `/api/gain` | JSON number 0–76 dB; live receiver only. |
| POST | `/api/averages` | JSON integer 1–32; live receiver only. |
| POST | `/api/image-reject` | JSON boolean; available live paired 56 MS/s capture only. |

Receiver-setting POSTs retain their existing 128-byte body limit and return
the accepted JSON value. Their legacy errors are HTML, unlike the bookmark
API's structured JSON errors. Gain, averages and antenna expose requested
versus captured values. On an antenna switch, wait for `antenna` to match
`requested_antenna` in `/api/sweep`. The active IQ capture reports its own
`antenna`, and `antenna_error` reports a failed hardware switch.

`rx_overload` in `/api/sweep` reports the active AD9361 receive chain's detector
flags with `--fpga-band-sweep`. `null` means unavailable or awaiting a reading,
and `0` means no detector flag was seen. The integer uses bit 4 for large
front-end (LMT) overload, bit 3 for small LMT overload, bit 2 for large ADC
overload, bit 1 for small ADC overload, and bit 0 for digital saturation. Peak
flags can latch until a gain change or detector reset. The server holds the
last flagged reading for one second across retunes so brief events remain
visible. This status follows live capture and has no per-bin attribution.

The generic `/api/focus` endpoint does not force another browser's local
view to navigate; use bookmark recall for synchronised bookmark navigation.
Freeze, trace selection, panel layout and colour ranges remain browser-local;
this is not a general browser-automation API or an MCP server.

## Channel receiver

Channel processing uses the continuous IQ feeding the spectrum. SciPy is
optional for spectrum-only operation. Narrow channels and IQ streams use the
running capture. Air Band Monitor requests continuous capture across its
full passband. Audio and IQ wait if a survey change leaves the channel
outside the running capture.

| Method | Route | Contract |
| --- | --- | --- |
| GET | `/api/listen` | Returns the primary channel's settings and measurements, the shared continuous `capture`, and `channels` with the ID, settings, revision, measurements, and stream format of each independently added channel. Measurements are `null` when unavailable. This state also appears as `listen` in `/api/sweep`. |
| POST | `/api/listen` | Activate or change the primary channel. Wrap edits as `{"settings":{…},"revision":123}` to reject stale changes with 409. Send JSON `null` to stop the primary, or `{"stop":"full"}` to stop all channels and any Air Band Monitor session, and resume the full sweep. Returns the listening state and `survey_focus`. |
| GET | `/api/listen/audio` | Stream framed signed 16-bit little-endian PCM at 48 kHz. The `X-Audio-Channels` response header is `1` for mono or `2` for interleaved left/right stereo. Requires an active audio mode. |
| GET | `/api/listen/iq` | Stream framed complex float32, interleaved little-endian I then Q. `X-IQ-Rate-Hz` gives the sample rate in samples per second. |
| POST | `/api/listen/channels` | Add a channel. Send the same settings object as for the primary channel. |
| POST | `/api/listen/channels/{id}` | Update or stop one added channel with `{"settings":{…},"revision":123}`. Use `"settings":null` to stop it. |
| GET | `/api/listen/channels/{id}/audio`, `/api/listen/channels/{id}/iq` | Stream the added channel in the same format as the primary stream. |
| POST | `/api/listen/dab-station`, `/api/listen/channels/{id}/dab-station` | Select a station in the current ensemble with `{"station":"C234:3","revision":123}`, or use `"station":null` to clear the selection. Returns the channel state. |
| GET | `/api/listen/dab-logo/{logo_id}`, `/api/listen/channels/{id}/dab-logo/{logo_id}` | Fetch the currently selected station's over-the-air PNG or JPEG. Returns 404 when the logo is absent or no longer current. |
| GET | `/api/listen/acars` | Returns `{"messages": [...]}` with up to 100 VHF ACARS blocks, newest first. |
| GET | `/api/listen/paging` | Returns `{"messages": [...]}` with up to 100 decoded pager messages, newest first. |
| GET | `/api/listen/telemetry` | Returns `{"messages": [...]}` with up to 100 CRC-validated VHF telemetry packets, newest first. |
| GET | `/api/listen/burst-fsk` | Returns `{"messages": [...]}` with up to 100 integrity-checked Zigbee, 2DD4 FSK, and RAMSES frames, newest first. |
| GET | `/api/listen/ramses-devices` | Returns the primary channel's RAMSES device map. |
| GET | `/api/listen/channels/{id}/ramses-devices` | Returns an added channel's RAMSES device map. |
| GET | `/api/listen/vhf-qpsk` | Returns `{"messages": [...]}` with up to 100 recovered VHF QPSK frames, newest first. |
| POST | `/api/listen/orbit-peer` | Send the running Orbit channel's exact tune as `{"frequency_hz":154908200}`. Adds its observed peer or selects an existing Orbit channel covering it. Returns the listening state, `peer_channel_id` (`null` for the primary), and `survey_focus` covering both frequencies. Returns 409 if the peer is unknown or cannot fit the shared capture. |
| GET | `/api/listen/vhf-qpsk.pcapng` | Download recent Orbit radio packets, recovered Ethernet and alternate-sync observations. Add `?live=1` to capture new records while Orbit LN decoding is active. |
| POST | `/api/listen/orbit-capture` | Send `{"action":"start","revision":123,"orbit_generation":4}` using the current values from the listening state. Omitting `orbit_generation` is supported for older clients. Send `{"action":"stop"}` to finish recording or `{"action":"open"}` to open the latest saved capture on the receiver desktop. Returns the listening state. |
| GET | `/api/listen/orbit-capture.pcapng` | Download the latest finalized on-demand capture. |
| GET | `/api/listen/orbit-ln.lua` | Download the Lua definitions for the Orbit radio and PHY interfaces. |

`frequency_hz` is an integer in 70 MHz–6 GHz. It marks the carrier edge for
`usb` and `lsb` and the filter centre for `nfm`, `wfm`, `wfm_stereo`, `am`, `acars`, `pager`, `telemetry`, `zigbee_100k`, `fsk_4800`, `fsk_2000`, `ramses`, `vhf_qpsk`, `iq` and `dab`.
`filter_hz` is an optional integer. Defaults are 2,700 Hz for USB and LSB,
12,500 Hz for NFM and Orbit LN, 200,000 Hz for WFM mono, 220,000 Hz for WFM Stereo, 10,000 Hz for AM and ACARS, 20,000 Hz for Pager and Telemetry, and 25,000 Hz for IQ.
`iq` accepts filters from 1,000 to 56,000,000 Hz that fit the current continuous
capture. It streams at 48,000 samples/s through 40,000 Hz, 480,000 samples/s
through 400,000 Hz, and 2,048,000 samples/s through 1,640,000 Hz. Wider filters
use the capture rate or an integer decimation of it, with enough room for
the filter transition when decimating. Legacy `iq_wide` and `iq_dab` requests
and bookmarks resolve to `iq` and keep their previous filter presets.
`dab` uses a fixed 1,640,000 Hz filter tuned to the exact DAB
block centre. `dab` produces 48 kHz stereo PCM, duplicating mono, with
`X-Audio-Buffer-Ms: 240` to accommodate OFDM/audio superframe bursts. Its `dab`
state reports ensemble lock and ID, station IDs and labels, codec availability,
the selected station, and whether station audio is being decoded. The selected
station's `now_playing` contains `text` (Dynamic Label), `title` and `artist`
(DL Plus, or `null`), and `dl_plus_seen` (whether a linked tag command was
decoded since selection). It is `null` before a component is available and
clears on station changes. `station_logo` similarly contains its content
`id`, `width`, and `height` once a matched SPI logo is assembled, or `null`.
Image bytes are served separately so sweep polling never carries an image.
Station changes leave the RF tune and channel revision intact.

`squelch_dbfs` is an integer from −140 to 0 or `null` for off. FM audio accepts
`deemphasis_us` of 50 (default) or 75. An acknowledged `revision` is applied
when it matches `applied_revision`. Errors use `{"error":"…"}`.

Channels may use different demodulators, including on the same frequency.
They share one receiver capture. A new or changed passband outside the current
continuous capture, or a stale edit revision, returns 409. A missing channel
returns 404. Missing decoder dependencies return 503. ACARS, pager, telemetry,
and Orbit logs include records from all running channels of that mode.

**Air Band Monitor** uses `mode: "air_band_monitor"` and `frequency_hz: 127487500`.
Its fixed `filter_hz` is 19025000, spanning 117.975–137 MHz. Starting the
channel sets survey focus to that range and keeps acquisition there while the
user pans or zooms. The channel has no live audio stream. Its detected AM
clips remain available from `GET /api/band-monitor` and
`GET /api/band-monitor/audio/{id}.wav` after the channel stops.

Each frame starts with a little-endian unsigned 32-bit epoch, sequence, and
sample count, in that order. An audio sample frame uses two bytes in mono or
four in stereo. An IQ sample uses eight bytes. A new epoch, a sequence gap,
or a new sequence with zero samples signals a discontinuity. A repeated
zero-sample frame is a heartbeat. HTTP reads may split or combine frames.
The stream ends when the channel stops or its format changes. Reconnect to the
same IQ URL after a rate change. Stereo fallback sends mono on both channels.

ACARS decodes the 2,400 bit/s AM-MSK waveform and accepts blocks that pass
character parity and the block checksum. Squelch applies to audio modes.
Each block contains a receiver-assigned `id`, UTC `received_at`, tuned
`frequency_hz`, `aircraft` address, `mode`, `label`, `block_id`, and `text`.
`wire_text` preserves the original ASCII payload and line endings for message
parsers. `text` uses LF line endings and visible symbols for display controls.
`more` indicates an ETB terminator in a multi-block message. Blocks remain
separate and the in-memory log survives channel changes and browser reloads.
`acars_revision` in the listen state increments for each received block.
The receiver starts with an empty log on process restart.

Pager mode passes flat FM discriminator samples to multimon-ng to decode POCSAG
at 512, 1200, and 2400 baud and FLEX. The listen state reports dependency
availability as `paging_available` and increments `paging_revision` for each
received page. Each page contains `id`, UTC `received_at`, tuned `frequency_hz`,
`protocol`, `baud`, capcode `address`, message `kind` and `text`, and `function`
for POCSAG. Tone-only pages have empty text. The log stays in memory across
channel changes and browser reloads and resets when the receiver restarts.

Telemetry mode recognizes the Manchester-coded 2-FSK bursts observed on
153.100 MHz. It accepts 12-byte frames starting with `50 08` after UART framing
and CRC-16/MODBUS verification. The CRC covers the length and payload bytes.
Each packet contains `id`, UTC `received_at`, tuned `frequency_hz`, a 24-bit
`transmitter_id`, the inferred 24-bit `pulse_count`, and the entire frame
as space-separated `raw_hex`. `telemetry_revision` increments for each
accepted packet. The log resets on receiver restart.

The dashboard's **Burst FSK** output receives the following modes
from the primary channel and any independently added channels.

- `zigbee_100k` uses a 200 kHz default filter (160–240 kHz). It accepts the
  captured GB Smart Energy 100 ksymbol/s uncoded frames with sync `904E`,
  PN9 whitening and a two-byte FCS. `raw_hex` contains IEEE 802.15.4 MAC bytes
  with the FCS. The receiver exposes unencrypted header fields and leaves
  encrypted network payloads as bytes.
- `fsk_4800` uses a 120 kHz default filter (100–160 kHz). It recognizes the
  captured 4.8 kbit/s frames with sync `2DD4`, one payload-length byte,
  that many payload bytes, and a big-endian CRC-16 using polynomial `8005`
  with zero initialization and final XOR. The CRC covers the length and
  payload. The capture contains lengths `0C` and `0D`. Records include
  `payload_bytes`, `payload_hex`, the first two payload bytes when present
  as `prefix`, and the full frame after sync as `raw_hex`.
  The observed report/reply layout also exposes `packet_role`
  (`report` for type `04` or `08`, `reply` for type `07`),
  `message_type`, the eight bytes as `body_hex`, and the full `slot_byte`.
  The `0D` layout also has an `extension_byte`. These fields are annotations
  for the observed layouts. Other CRC-valid lengths and types remain available
  as raw frames.
- `fsk_2000` uses a 70 kHz default filter (55–90 kHz). It accepts the ten
  bytes following the `2DD4` sync word observed at 868.365 MHz. The final
  byte equals `(sum(frame[:9]) & 0xFF) ^ 0xD3`. Records expose it as `fcs`
  with `fcs_kind: "checksum"`. The first two bytes appear as `prefix`,
  the third as `message_type`, and the six data bytes as `body_hex`.
  Types `05` and `0A` are reports and `65` and `6A` are replies.
  Reports include
  `estimated_battery_voltage_v` from bytes 4–5 divided by 100 and
  `estimated_temperature_c` from bytes 6–7 divided by 10. Both words are
  read big-endian. These units are inferred from captures.
- `ramses` uses a 180 kHz default filter (160–240 kHz) for the 38.4 kbaud
  Honeywell FSK bursts observed near 868.301 MHz. It unwraps UART and
  Manchester, then checks the declared length and the one-byte additive
  checksum. Records include `verb`, `opcode`, `source`, `destination`,
  `addresses`, `payload_hex`, `frame_header`, and `ramses_variant`. Clear
  payloads may include `decoded_payload` (an object or array of objects),
  `setpoints_c`, `temperatures_c`, `relay_demand_percent`, or `device_model`.
  `payload_status` is `decoded`, `request`, `raw`, or `protected`. The
  `request` status identifies recognized requests with a zero selector
  and no decoded arguments. A `raw` packet
  passed the frame checksum and its payload is available as hex. The optional
  `make ramses-setup` target installs the pinned RAMSES-RF receive-only
  payload registry under `build/ramses/python` for expanded clear-payload
  coverage. It requires Python 3.13 or newer and `uv`. Restart the receiver
  after installing it. Built-in decoders cover fields observed in the local
  captures. [RAMSES-RF decoder reference](https://github.com/ramses-rf/ramses_rf/tree/0.61.5/src/ramses_rf/payloads)
- High-header-bit Honeywell frames retain `payload_opaque` and the complete
  payload hex. Recognized Jasper and RF3 prefix layouts expose
  `protected_prefix_hex`, `protected_body_hex`, and `packet_counter` (the
  low byte, 0–255). `packet_sequence` is the big-endian interpretation of
  bytes 3–4, consistent with published RF3 captures. The suffix is shown as
  opaque bytes. [RF3 sequence analysis](https://github.com/ramses-rf/ramses_rf/issues/332#issuecomment-3511396508)

Each mode checks its CRC or checksum before logging. The records include `mode`,
`frequency_hz`, `carrier_offset_hz`, `spectral_inversion`, `received_at`,
and `id`. A conjugated capture may be from an LO image. The listen state
increments `burst_fsk_revision` for every accepted frame. The in-memory log
survives channel changes and resets on receiver restart.

The RAMSES device map is per active channel and starts when its RAMSES
passband is selected. It collects device addresses, reported models, decoded
zone indexes, message counts, and directed links independently of the 100-frame
log. A link represents packets addressed from one device to another. Each
device's `recent_minutes` contains nonempty `[unix_minute, transmitted_count]`
buckets for the most recent 60 minutes, including `current_minute`. First
and last observations, totals, and links cover the active passband session.
The map retains up to 256 devices and 512 links in memory. Changing the
passband or restarting the receiver starts a new session.

VHF QPSK mode accepts 10 ksymbol/s bursts with the CML 4-QAM sync word
`11D12212122E`, the observed pilot pattern, and the header code. GE MDS Orbit
9.6.4 uses this word in the default CML profile of `lib/firmware/ln_nic.bin`.
Its P3.0 value `181E` also matches the recovered 24-symbol preamble, which
repeats the four Gray-mapped symbols in `1E`. Other CML-based radios can use
the same sync word.
[CML evaluation scripts](https://cmlmicro.com/products/data-modems/product/cmx7164-multi-mode-wireless-data-modem/) ·
[GE MDS Orbit firmware](https://www.gevernova.com/electrification/node/24048)

The decoder also recognizes a mirrored version of that sync followed by three
verified pilot pairs at the observed phase. Those records expose
`phy_variant: "alternate_sync"`, `id`, `received_at`, `frequency_hz`,
`duration_ms`, `pilot_pairs` and `sync_correlation`. The pilot count includes
additional pairs that match the observed phase and amplitude.
The tracker can bridge one weak pair if the burst envelope agrees with the
pilot span, both closing pairs are verified, and the burst ends with the
observed `+I, −I` marker followed by a power drop. If present,
`unverified_pilot_pair` is its one-based position. It is excluded from the
verified count and from phase estimation. `end_marker_verified` is present
when the marker is confirmed.
`data_symbol_samples` gives the complex `[I, Q]` symbol estimates, in
transmission order, from the first pilot pair to the last verified pair.
There are 16 data positions per complete pilot interval. The estimates use the pilot
phase convention and are scaled by the median pilot gain.
When the 64-QAM trellis, length and MAC checksum verify, the observation
also includes `modulation: "64-QAM"`, `host_descriptor`, `header_extra_bits`,
`padding_symbols`, `host_payload_hex` and the decoded Orbit MAC fields.
The first six data symbols carry a two-byte host descriptor and four extra
bits, followed by terminated data blocks and padding to the pilot interval.
When the closest trellis paths fail verification, the decoder can try the
runner-up path in one body block of a strong 64-QAM burst. The recovered
packet must pass the MAC CRC and parse as clear Orbit management with a
matching address echo and a valid IPv4 list. A recovery exposes the
one-based `body_recovered_block` in JSON and identifies it in the PCAPNG comment.
After a complete alternate burst remains undecoded, the receiver can check
its waveform against a CRC-verified ordinary AES-CCM packet received on the
same carrier within 100 ms. Both independent gain fits must identify the
same header, control and received CRC, and the body blocks must match the
reference. A successful match emits a recovery with the original timestamp
and `qam64_reference_sync_sample` identifying the later reception. The
capture retains the original PHY record and writes the recovered MAC once.
The channel moves that burst from the undecoded count to the verified
64-QAM count when the match arrives.
An alternate burst with a verified ending can include `constellation_fit`.
This reports `modulation`, `rms_symbol_error_pct`, `grid_points`, and
`trailing_equal_symbols` when the samples support an eight-by-eight QAM grid.
The error is measured on odd positions after fitting on even positions.
Equal final symbols remain in `data_symbol_samples`.

Each `vhf_qpsk` channel decodes one Orbit LN frequency. Use the channel
routes to add or change Orbit channels independently of other demodulators.
Existing clients can still set the primary Orbit tune and its carrier list
with `{"settings":{…},"additional_channels":[…],"revision":123}` on
`/api/listen`. The legacy list accepts up to six Orbit channels including
the primary. Its settings appear in `additional_channels`.

`orbit_peers` lists the selected tunes whose filters contain a nominal
carrier from the locally observed duplex pairs. At 154.6573, 154.7823,
and 154.9073 MHz, the observed uplinks are 11 MHz lower. Each hint gives
`tuned_frequency_hz`, `carrier_frequency_hz`, `peer_frequency_hz`,
`role`, `peer_role`, `peer_configured`, and `evidence: "observed_exchange"`.
CRC-verified frames with matching MAC direction include the pairing as
`orbit_peer`, and PCAPNG comments name the observed peer. The frequency
pairing comes from timed request and grant matches in shared-clock captures.

Live decoder records include `sample_clock_start` and `sync_sample`. The
latter is a sample index at 240 kS/s, relative to the start of a contiguous
capture segment shared by all active Orbit channels.
`received_at` adds that offset to an approximate UTC anchor measured at
the receiver tap. A capture gap resets the segment. Use the sample offsets
within one segment to compare bursts across carriers.

Each frame with the original sync contains `id`, UTC `received_at`,
`frequency_hz`, `symbol_count`, `duration_ms`, `marker_hex`, `header_hex`,
`header_field`, `pilot_pairs`, `sync_correlation`, and `coded_body_hex`.
In `header_field`, the first recovered bit is the low bit.
`previous_frame_interval_ms`, when present, is the sample-clock interval from
the previous accepted frame on the same uninterrupted channel. The optional
`header_field_relation` marks the observed `repeated` pattern on short burst
pairs near 30 ms and `low_bit_flipped` on 106-to-88-symbol pairs near 39 ms.
`decoded_sections` contains hex values and their exact bit counts. The hex
values represent integers with any partial nibble padded on the left.
`body_block_bytes` gives the size of a body section in host bytes when the
section layout is known and the body was recovered. The coded section length
in nibbles is `ceil(8 × body_block_bytes / 3) + 2`. `host_descriptor` yields
the `length_bytes`, `block_index`, and `block_bytes` when the decoded header
agrees with the burst size. `host_payload_hex` contains the host packet in
wire byte order, trimmed to `length_bytes`. `mac_crc_verified` checks the
Orbit MAC CRC-8 over those bytes. A valid `orbit_mac` contains the frame type
and control byte, with the link address, sequence, and retry fields where
the frame type carries them. Addresses are hex in wire order.
An access-point poll includes `poll_cycle_bit` for bit 6 of the control byte.
The vendor scheduler can use this bit to indicate the phase of an alternating
poll cycle.
Four-byte MAC type 2 is a remote transmit request with a two-byte link
address.
For data, `direction` identifies packets with the reserved access-point
address `FFFE` at the source or next hop.
The observed `04`, `05`, and `45` data wrappers expose the AES-CCM protection mode and its
five-byte big-endian `wrapper_counter`, `ciphertext_bytes`, and
`authentication_tag_bytes`. The `05` and `45` wrappers expose `payload_compression`
as `LZO`. The application bytes remain encrypted.
The observed clear `02` wrapper exposes `aggregate_children` when the child
length table accounts for the complete container. Each entry has `size_bytes`,
`wrapper_type_hex`, and the same protection metadata when the child carries
the observed AES-CCM wrapper. A validated clear child has an `ethernet` object
with the same fields as a top-level `orbit_ethernet` record. PCAPNG includes
the child's Ethernet bytes at its parent radio packet's timestamp.
`orbit_ethernet` describes a validated plain or LZO-compressed Ethernet
frame, including its source and destination MAC addresses. EAPOL-Key records
include the version and body length. RSN Key descriptors expose the
`descriptor_version`, `key_information_hex`, `key_length_bytes`, and the
`key_ack`, `key_mic`, and `key_data_encrypted` flags. The 64-bit
`replay_counter` is a decimal string so JavaScript consumers retain full
precision. When the declared key data length matches the complete body,
`key_data_bytes` contains the length. A clear PMKID element is identified by
`key_data_element`.
The decoder recognizes Orbit's observed message 4 form with flags `028A`
and a populated MIC field. The `mic_populated` field describes the MIC
bytes, and `key_mic` describes the on-wire flag.
Plain 802.3 Orbit connection-management messages expose their protocol version,
network name and message type, plus the advertised primary IPv4 address,
security capabilities, device authentication mode, PSK mode and advertised
ROHC context-pair count when present. When the complete optional list fits
the frame, `network_ipv4_entries` contains each
`{"vlan_id": number, "address": string}` pair.
An IP information update with the complete AP time-reference extension contains
`network_time_reference` with `unix_seconds` as a decimal string and
`utc_offset_seconds` as a signed number.
Remote device information (management subtype `09`) carries a length-prefixed
Protobuf record. `network_device_information_bytes` reports the declared size.
`network_device_information` includes the fields present in the record.
The possible fields are `device_name`, `software_version`, `temperature`,
`alarm_active`, `rssi`, `link_quality`, `snr`, and `modulation_code`.
These values come from the sending radio. The numeric values use the units
and codes sent on the wire.
LZO decompression uses the receiver's `liblzo2` if available.
`body_code_verified` reports whether the recovered body satisfies the coding
and termination constraints. `body_corrected_symbols` is set to `1` when a
single ambiguous body symbol was corrected to pass those checks.
`coded_body_hex` preserves the received symbol decisions.
`header_corrected_symbols` is set to `1` when a single weak header symbol
is corrected. Such a record requires a unique terminated header codeword, a
descriptor consistent with the burst length, and a CRC-verified body that
decoded without symbol correction.
`long_body` appears when a 106-symbol body also
passes the observed fixed-bit, copy, and parity checks. Its `word_hex` and
`flag` describe the intermediate trellis bits. `section_layout_known` indicates whether the
observed burst length has a recognized section layout. `vhf_qpsk_revision`
increments for each accepted frame, and the log resets on receiver restart.

Both broadcast modes report `broadcast` telemetry in `/api/listen` and the
`listen` object of `/api/sweep`. `stereo_locked` reports stereo audio lock,
`pilot_detected` reports the narrow 19 kHz pilot detection, and
`pilot_level_percent` expresses pilot deviation relative to 75 kHz.
`stereo_blend_percent` is the applied gain on the stereo difference signal,
with 0 for mono output. These readings are unavailable during a capture gap.
The `rds` object contains
CRC-checked programme identification (`pi`), programme service name (`ps`),
RadioText (`radiotext`), programme type code (`pty`), traffic programme (`tp`),
and traffic announcement (`ta`). `radiotext_partial` flags an incomplete message.
The panel shows European RDS programme type names. `alternative_frequencies_hz`
contains FM alternatives decoded from type 0A groups, excluding the tuned
frequency, or `null` before a list is received. `block_quality` counts
`passed`, `corrected`, and `rejected` blocks once per aligned group over the
last five seconds of sampled reception. Corrections count CRC-supported block
recoveries before any further RadioText confirmation across repeats.
`radiotext_field` is `null` until the format is known. It contains `cells`, an
array of 64 (2A) or 32 (2B) characters in transmitted order, and `end`, the
zero-based message terminator position or `null` while unknown. Missing cells
and cells at or after the terminator are `null`. Received spaces are strings.
When RDS loses lock, `locked` becomes false and RadioText stays visible while
the same broadcast channel is selected. Reacquiring the same message fills in
its existing positions. A confirmed new message or station clears the field,
as does retuning or stopping the channel. [ITU-R stereo FM](https://www.itu.int/rec/R-REC-BS.450-4-201910-I/en) · [ITU-R RDS](https://www.itu.int/rec/R-REC-BS.643-4-202212-I/en)

### Wireshark captures

The Channel panel groups Orbit activity by RF carrier. **CRC OK** counts all
verified MAC frames. **Data** counts MAC type 4 frames within that total and
**64-QAM** counts verified frames decoded with 64-QAM. **Undecoded** counts
detected alternate-sync bursts without a verified MAC. Since the receiver
counts detected bursts only, the undecoded count cannot measure overall packet
loss. Changing an individual channel resets that channel's counters.

**Packet capture** on any Orbit tab records all configured Orbit channels
into one PCAPNG. Other tabs, the closed panel, and the closed browser leave
recording active. Changing an Orbit tune or the Orbit channel list finalizes
the recording. An included channel writes records while it receives eligible
frames within the IQ capture. Files are saved in
`${XDG_DATA_HOME:-$HOME/.local/share}/usrp-spectrum-analyser/captures`.
Normal shutdown, including SIGTERM, finalizes the recording. After an abrupt
exit, the next receiver start recovers complete PCAPNG blocks from an interrupted
recording as `*.recovered.pcapng`. The panel marks a recovered file as partial.
The panel opens or downloads the latest saved file and links to the Lua
definitions. **Open in Wireshark** launches Wireshark with that dissector on the
receiver desktop. **Download PCAPNG** is available for other machines.
The listening state reports activity in `orbit_activity` and capture status,
filename and errors in `orbit_capture`. Each entry in `orbit_capture.channels`
reports its RF frequency and the number of records written. The PCAPNG section
comment lists configured frequencies. An accepted record can write multiple packet entries.

For the separate recent-log export, use `/api/listen/vhf-qpsk.pcapng`.
Both exports use the same interfaces. **GE MDS Orbit LN** (private link
type USER0) carries CRC-verified MAC packets. **Recovered Orbit Ethernet**
(standard Ethernet) shares its timestamp and Orbit record ID with the
corresponding radio entry. **Orbit alternate sync** (private link type USER1)
carries PHY observations. Its 15-byte header consists of a version byte,
a 64-bit frequency in hertz, and three 16-bit fields for the duration in
hundredths of a millisecond, verified pilot-pair count and sync correlation
scaled by 1,000. Version `1` contains only the header. Version `2` appends
`16 × (pilot_pairs − 1)` complex symbol estimates as consecutive float32
`I, Q` pairs. Version `3` adds a uint16 before the sample data.
Bit 15 marks a verified end marker. Bits 0–14 contain the one-based
unverified pilot position, or zero. When that position is present,
the record contains `16 × pilot_pairs` complex estimates. Otherwise
it uses the version-2 sample count. When an alternate burst decodes to a
verified MAC, exports include both interfaces using the same time and record ID.
All multibyte fields use little-endian byte order. Timestamps reflect
the detected sync, with the shared sample clock anchored approximately to UTC.
Packet comments record the RF frequency, sync sample and, when available,
sample-clock spacing from the previous accepted burst on that carrier.
Use the clock start in the comments to distinguish uninterrupted segments.
Alternate-packet comments include any constellation fit. In Wireshark,
`frame.comment contains "64-QAM fit"` selects those packets.
In a live stream, a long burst may finish decoding after a later short burst.
Sort by timestamp to compare when their syncs occurred.

For a six-carrier capture, run `python3 -m scripts.orbit_link_timing capture.pcapng`
from the repository root. It checks all nine lower/upper combinations for
requests and grants with the same link ID and clock start. It matches each
grant to the nearest unmatched request 8–40 ms earlier. It counts a remote
data response once, after its matched grant and within 50 ms of the request.
Pass several capture paths to aggregate matched exchanges. Duplicate decoded
observations at the same frequency and sample on the same clock count once.

Wireshark reads the Ethernet interface directly. Load the included Lua dissector
to filter radio fields such as `orbit_ln.type`, `orbit_ln.address`,
`orbit_ln.network_name`, and `orbit_ln.counter`. The dissector separates the ciphertext
from its eight-byte authentication tag in the observed AES-CCM wrapper.
Wrapper `0x44` exposes the normal AES-CCM status byte, packet counter,
ciphertext and tag. Wrapper `0x06` also exposes the aggregate child count.
Its length table and child payloads are encrypted together in the outer body.
Management type `0x02` is a connection abort. `orbit_ln.management_link_id`
exposes the link ID in the management header, including on recovered Ethernet.
The packet list shows the Orbit management message name and the first three
advertised VLAN/IPv4 pairs. The packet tree groups the complete advertisement
by VLAN. Protected and aggregate data show their counters and child summaries.
Radio data rows use the Orbit link IDs in the Source and Destination columns.
Recovered Orbit management Ethernet rows use `Orbit Mgmt`, with the MAC
addresses available as `orbit_ln.ethernet_source` and `orbit_ln.ethernet_destination`.
Use `orbit_ln.type == 4 && orbit_ln.ipv4_vlan` to show radio frames with advertised
VLANs without counting the recovered Ethernet copies.
Use `orbit_ln.management_version == 0x0b && orbit_ln.ipv4_vlan` to show
version-11 advertisements, including associated device and device information
updates, on both the radio and recovered Ethernet interfaces.
Use `orbit_ln.management_type == 9` for remote device information.
Its fields include `orbit_ln.software_version` and `orbit_ln.device_rssi`.
Use `orbit_phy` to show alternate-sync observations, and filter their fields
with `orbit_phy.frequency_hz`, `orbit_phy.pilot_pairs`, and `orbit_phy.duration_ms`.
`orbit_phy.data_symbol_count` and `orbit_phy.data_symbol_samples` select
the symbol data. `orbit_phy.unverified_pilot_pair` selects the position
of a bridged pilot pair, and `orbit_phy.end_marker` selects a verified end.

For automatic loading on startup, copy or link `scripts/orbit-ln.lua` into
Wireshark's Personal Lua Plugins folder, shown under **Help → About Wireshark →
Folders**. On Linux this is normally `~/.local/lib/wireshark/plugins/`.
Start a new Wireshark process after installing it. Wireshark can also load the
dissector for one launch.

```bash
wireshark -X lua_script:scripts/orbit-ln.lua -r orbit-vhf.pcapng
```

Start Orbit LN decoding in the dashboard, then pipe the live endpoint into
Wireshark. It starts at connection time and ends when you stop or change the
decoded channel. The same endpoint can be saved to disk with `curl -o`.

```bash
curl --no-buffer --fail 'http://127.0.0.1:8000/api/listen/vhf-qpsk.pcapng?live=1' |
  wireshark -X lua_script:scripts/orbit-ln.lua -k -i -
```

## Autonomous survey

The application surveys 70 MHz–6 GHz by default with overlapping receiver hops.
The default paired 56 MS/s setup also samples the shifted hop plans. Each
candidate is checked individually through physical LO retunes. The report
includes the actual LO and DSP frequency, peak evidence at the candidate and
predicted image frequencies, and overloaded or incomplete hop coverage.
The detector groups sustained broadband energy before ranking narrow peaks.
Each hop admits up to 32 candidates. `candidate_limit_exceeded` records
additional detections in the same hop.
Receiver-specific sensitivity and intermittent activity affect what appears in
any given survey. Wide or weak signals can remain unresolved.

| Method | Route | Result |
| --- | --- | --- |
| GET | `/api/survey` | Current job state, `id`, captured and total hop counts, current target, and candidate counts. |
| GET | `/api/survey/report` | Run settings, coverage and a page of candidates with observations. Pass `after` with a prior `next_after`, `limit` from 1 to 200, `run` for a saved run ID, or `coverage=0` to omit the hop list. |
| POST | `/api/survey` | Control one survey with a JSON action object. |

| Action | Additional fields | Behavior |
| --- | --- | --- |
| `start` | Optional `low_hz`, `high_hz`, `threshold_db` (8–35, default 13), `save_bookmarks` (boolean, default false) | Start a new job. Stop active channels and Air Band Monitor first. |
| `pause` | None | Checkpoint the current job and return the receiver to the manual view. |
| `resume` | None | Continue the current paused job with its original antenna, gain, averages and receiver setup. |
| `prioritize` | `candidate_id` | Advance an already queued candidate. |
| `try_decoder` | `candidate_id`, `mode`, optional integer `frequency_hz` | Queue a bounded trial on verified RF. Modes are `wfm_stereo`, `dab`, `acars`, `telemetry`, `zigbee_100k`, `fsk_4800`, `fsk_2000`, and `ramses`. Resume if the job was paused or complete. |
| `save` | `candidate_id` | Save or return the bookmark ID associated with a verified candidate. Repeat calls reuse an existing matching bookmark. |

`verified` requires detections at a fixed RF frequency in clean captures at two
or more distinct LO settings. `mirror` requires a stronger plausible parent
and a matching moving image. `unresolved` means the retune evidence remained
insufficient after a bounded revisit. `duplicate` links a repeat detection to
the same identified FM station. `overlap` links a weak, narrower detection to
stronger FM in the same passband for review. Trial captures can confirm broadcast FM,
DAB or supported packet modes where sufficient valid frames arrive. Automatic
trials cover broadcast FM and probable DAB widths. A verified signal with
unknown modulation gets an IQ recall preset. Manual receiver changes pause the
job. Surveys and their bookmark links persist in the bookmark SQLite file, with
interrupted jobs reopening in the paused state.

Start a review-only broadcast FM pilot through the same interface the dashboard
uses.

```bash
curl --fail-with-body http://127.0.0.1:8000/api/survey \
  -H 'Content-Type: application/json' \
  --data '{"action":"start","low_hz":87500000,"high_hz":108000000}'
curl --fail-with-body 'http://127.0.0.1:8000/api/survey/report?coverage=0&limit=20'
```

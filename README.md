# USRP B210 spectrum analyser

A receive-only web dashboard for the **Kintex-7 B210 clone** identified by UHD as `Custom_SDR_B210` (`type=b200,product=B210`). It sweeps 70 MHz–6 GHz and switches to continuous capture when the zoom fits within 56 MHz.

![B210 dashboard showing a 1.54–3.00 GHz spectrum sweep above its waterfall history](docs/dashboard.webp)

Before loading the bundled FPGA image, verify that your board matches the `xc7k325tffg676-2` FPGA and pinout in the [clone schematic](docs/hardware-schematic/USRP_B210.pdf).

## Run the dashboard

Build the React frontend from the repository root. Use Node.js 24.x or Node.js 22.13+ from the 22.x line, with npm.

```sh
npm ci
npm run build
```

Install Python 3 and NumPy on the receiver computer. To try the dashboard with **simulated RF data**, run:

```sh
python3 -m src.spectrum.backend --demo
```

For the live dashboard, install UHD with its Python bindings on the computer connected to the radio, then run:

```sh
python3 -m src.spectrum.backend --antenna TX/RX --fpga-band-sweep
```

Existing scripts and service definitions can use the launcher at `src/spectrum/server.py` with the same arguments.

Open the [local dashboard](http://127.0.0.1:8000). The live command starts on **RF A · TX/RX** and loads the bundled FPGA image into RAM. Use **RX antenna** in the dashboard to switch between TX/RX and RX2 on RF A or RF B. The spectrum and active channel use the selected input. A switch briefly pauses capture while the new input starts. To set the starting port, use `--antenna A:TX/RX`, `A:RX2`, `B:TX/RX`, or `B:RX2`. Omit `--fpga-band-sweep` for ordinary UHD operation.

Vite builds into `build/spectrum/`. The Python process serves that directory's dashboard at `/`, its bundles at `/assets/`, and the receiver API at `/api/` on the same loopback port. Build in the checkout or copy the entire `build/spectrum/` directory to the same location in the target checkout. Node is only needed where you build or develop the frontend. The dashboard assumes the URL base is `/` and has one page, with no route fallback needed.

Vivado is needed only to rebuild the image. To install a system-wide copy, run `sudo make firmware-install-retune` and pass its path explicitly with `--fpga-band-sweep /usr/local/share/uhd/images/usrp_b210_retune.bin`. The target checks the bundled SHA-256 and installs alongside UHD's normal image. Stop the dashboard before opening the radio in another application. [Firmware build and validation](docs/firmware-build.md)

## Inspect a signal

- Scroll over the spectrum or waterfall to step through rounded bandwidths around the pointer, including each receiver rate threshold. Drag to pan, or hold **Shift** while dragging to select an exact range. **Full spectrum** returns to 70 MHz–6 GHz.
- Turn on **View only** in the plot toolbox to zoom and pan both charts while the receiver continues capturing its wide band. Select **Captured band** or press **Home** on either chart to zoom back out. Historical views use the same controls and keep your zoom as you step through captures covering that frequency range. The bin-width readout shows the available detail at the current zoom.
- With keyboard focus on either chart, use **+** or **−** to zoom, **←** or **→** to pan, and **Home** for the full spectrum. On the power axis, use **+** or **−** to scale, **↑** or **↓** to pan, and **Home** to reset.
- On the left dBFS axis, drag to pan vertically, scroll to scale around the pointer, or double-click to reset to −120 through 0 dBFS.
- Drag the divider to resize both panels, or focus it and use **↑**, **↓**, **Home**, or **End**. A taller waterfall shows more history at one device pixel per row.
- With the default live settings, a span of 56 MHz or less uses continuous capture. Narrow views avoid DC and filter roll-off where possible. The full-width view includes both regions, where power readings can be less reliable.
- Hover to read frequency and the displayed bin width. Use **Peak hold** to show or hide the amber trace, which retains recent peaks for roughly 200–400 ms. The waterfall shows frequency horizontally and recent sweeps vertically, with the newest row at the top.
- Select **Freeze** to pause both plots while the receiver keeps collecting. Drag or scroll **Display history** to review a capture, or use the arrow keys on the slider to step one capture at a time. While paused you can also scroll the waterfall to move through time. The capture at the top of the waterfall is the one shown in the spectrum. Select **Go live** to return to the newest capture.
- The browser keeps up to ten minutes of display history per open dashboard. Each archived trace retains up to 2,048 frequency bins at 1 dB resolution, including waterfall peaks where available. IndexedDB stores older captures in 32-capture blocks. At 25 updates per second, a continuous capture with three traces uses about 88 MiB of packed storage over ten minutes. The archive caps packed data at 96 MiB, plus browser storage overhead. The cache holds about 3 MiB of packed continuous data, with up to 8 MiB for captures with more traces, plus the timeline index and canvas. The selected capture loads first, then the waterfall reads the older blocks it needs for the visible rows. Reloading or closing resets the timeline. If IndexedDB is unavailable, **Display history** shows the duration retained by its shorter in-memory buffer.
- The live waterfall uses finer captured bins when zoomed in and keeps up to 8 MiB of recent waterfall detail in memory for zooming, freezing, and scrolling. Use **Browse archive** for native bins from older full-band sweeps.
- Turn on **Auto range** to fit the waterfall color scale to the noise floor and strongest peak, and refit it after zooming, panning, or retuning. Turn it off to keep the current limits. Dragging either handle switches to manual control. Color changes apply across the visible history.
- **Image reject** displays the lowest reading at each frequency across three sweeps. It uses the normal plan and two plans shifted by up to +5 and −5 MHz. Choose **Raw A**, **Raw B**, or **Raw C** to inspect unmodified data, including bursts seen in only one sweep. Images that land at the same frequency in all three sweeps can remain visible.
- The default sweep uses 56 MS/s, 56 MHz analog bandwidth, and a 16,384-point FFT with 3.42 kHz spacing. The finest stitched display bins are 3.77 kHz. Fixed tuning uses the lowest row that covers the view. The receiver switches clocks once the focus has settled for 250 ms, briefly pausing RX. At 8 MHz or less, it decimates from a 56 MHz clock. FFT spacing is at most 427 Hz at spans of 2 MHz or less and about 214 Hz at 500 kHz or less.
- **FFT averages** sets the number of FFT blocks averaged per capture, from 1 to 32. The default is 8. Higher counts smooth the noise floor and take longer to capture. Use `--averages N` to set the starting value.

| Maximum visible span (MHz) | Master clock (MHz) | Sample rate (MS/s) |
| ---: | ---: | ---: |
| 56 | 56 | 56 |
| 36 | 52 | 52 |
| 32 | 48 | 48 |
| 28 | 40 | 40 |
| 22 | 32 | 32 |
| 8 | 56 | 28 |
| 4 | 56 | 14 |
| 2.6 | 56 | 9.333 |
| 2 | 56 | 7 |
| 1.6 | 56 | 5.6 |
| 1.3 | 56 | 4.667 |
| 1.1 | 56 | 4 |
| 1 | 56 | 3.5 |

## Record the full spectrum

Start the receiver with `--spectrum-archive /path/to/dedicated/archive --history-hours 24 --history-max-gib 256` in addition to the usual flags. Use **Full spectrum** for acquisition and **View only** to inspect a narrower frequency range while it records. The archive contains the raw power of every bin published by each completed 70 MHz–6 GHz sweep, plus two coarser levels for wide views. Power is stored at 1 dB resolution. A complete sweep occupies about 1.60 MiB, or about 135 GiB per 24 hours at one sweep per second. Retention uses the earlier of the age and size limits. Focused captures and receiver interruptions leave gaps in this full-band archive.

Select **Browse archive** to review recorded sweeps, including after a dashboard reload or receiver restart. Use the time-scale selector, drag the time slider, or enter a local date and time. Arrow keys step through sweeps, **Page Up/Down** jumps a visible time window, and **Ctrl-scroll** over the timeline changes its scale. Zoom or pan frequency independently in the charts. The server serves the requested frequency slice and the visible waterfall rows. **Go live** returns to the receiver display.

The **24-hour activity** strip follows the frequency range shown in the charts. Each minute shows the strongest power rise between adjacent sweeps in that band. Click a peak to open the sweep that produced it, or focus the strip and use **Left/Right** to jump between peaks. Quiet recorded minutes appear as a thin line and gaps are blank. The receiver indexes existing recordings in the background and adds newly completed minutes as it records. The activity index uses up to about 6.75 GiB per day and counts toward the archive disk limit.

## Select a channel

Install SciPy alongside NumPy on the receiver. Rebuild the dashboard with `npm run build` and start the server with your usual options. Select **Channel** next to **Bookmarks** in the plot toolbar to open its side panel. Click the spectrum or waterfall to select a channel, or enter the frequency directly. The shaded passband shows the filter width and sideband.

- Use **Add channel** to pick a frequency, demodulator, and filter, then select **Start channel**. Each running channel has its own tab and a matching frequency marker on the spectrum and waterfall. Drag a marker or use Left and Right on the focused marker to retune that channel. Drag the selected spectrum marker’s filter edges to change bandwidth at the tuned frequency. The Air Band Monitor marker selects its tab and marks its fixed centre frequency. Audio and IQ channels have their own playback or stream controls, and decoded messages appear together in **Output**.
- Choose USB, LSB, NFM, WFM, WFM Stereo, or AM and select **Listen**. Choose **IQ** for a channel-filtered complex sample stream and copy its URL from the panel. Settings apply as you change them while the channel is active.
- **IQ** accepts filters from 1 kHz up to the available continuous capture, with a 56 MHz receiver limit. The stream rate follows the filter bandwidth. For simultaneous Orbit analysis, set the filter to **320 kHz** and tune to **154.7823 MHz** to capture all three carriers on one sample clock.
- Choose **ACARS** and select **Start ACARS decoding** for the 2,400 bit/s VHF aircraft data link. The receiver keeps the latest 100 checksum-verified radio blocks in memory until it restarts. The dashboard joins matching downlink blocks and passes complete payloads to the pinned [Airframes decoder](https://github.com/holozip/acars-decoder-typescript/tree/master). Select **Open ACARS output** to browse messages.
- Choose **Pager · POCSAG / FLEX**, enter the paging carrier frequency, and select **Start pager decoding**. One tuned channel detects POCSAG at 512, 1200, and 2400 baud and FLEX. Select **Open pager output** to browse the latest 100 pages held in memory. Run `make paging-setup` with a C compiler and CMake to build [multimon-ng 1.6.1](https://github.com/EliasOenal/multimon-ng/releases/tag/1.6.1) locally, then restart the receiver. The receiver can also use multimon-ng 1.6.1 or later from `PATH`.
- Choose **Telemetry · VHF pulse packets**, enter **153.100 MHz**, leave the filter at **20 kHz**, and select **Start telemetry decoding**. Select **Open telemetry output** to see the transmitter ID, likely pulse count, and raw bytes of each CRC-verified packet.
- Choose **Orbit LN · VHF QPSK / 64-QAM** for each Orbit carrier. All Orbit channels share the same sample clock in the PCAPNG. Install `liblzo2` on the receiver to decode LZO-compressed Ethernet frames.
- The Orbit tab shows **Observed uplink** on **154.6573**, **154.7823**, and **154.9073 MHz** and **Observed downlink** on their respective peers **143.6573**, **143.7823**, and **143.9073 MHz**. Use **Add uplink channel** or **Add downlink channel** to tune the peer and expand the shared view if needed.
- On any **Orbit LN** tab, **Packet capture** records all configured Orbit channels into one PCAPNG and shows the number of records written per frequency. Use **Open in Wireshark** or download the PCAPNG and the [Wireshark definitions](scripts/orbit-ln.lua).
- Choose **Air Band Monitor** to start a **19.025 MHz** channel spanning **117.975–137 MHz**. It tunes the receiver to cover the civil VHF airband and records detected AM transmissions as individual clips. Find autoplay, timeline controls, and **Open airband output** under **Channel**.
- For narrow channels and IQ streams, zoom from a swept view before listening. All passbands must fit in the same continuous capture to receive at the same time. **Full spectrum** stops all channels and resumes the sweep.
- Broadcast FM has a 15 kHz audio passband and 50 or 75 µs de-emphasis. **WFM Stereo** locks to the stereo pilot and blends toward mono if the pilot fades. Both broadcast modes display the RDS station name, programme ID, and RadioText when received.
- The active channel panel shows power across the channel filter in dBFS and estimated SNR in dB using nearby noise. Leave squelch blank for continuous audio, or enter a threshold in dBFS. Play, pause, and volume apply to the current tab. **Freeze trace** pauses the display while audio continues.
- **+ Channel** opens a channel with the bookmark's frequency, demodulator, and filter. The receiver adjusts the shared IQ capture when needed to cover the bookmark and the running channels.

The active channel selection is shared between connected tabs. In `--demo`, zoom to a 2 MHz or narrower view around **98.600 MHz** to try stereo and RDS, **98.100 MHz** for WFM mono, or **433.920 MHz** for NFM. [Channel API and stream formats](docs/api.md#channel-receiver)

## Listen to DAB / DAB+

Choose **DAB / DAB+ · Digital radio** in Channel and tune to the exact block
centre (for example **216.928 MHz** for **11A**). Use a continuous capture
that covers the block; a 2.6–4 MHz view around it works well. Select **Start DAB**,
then choose a station when the ensemble appears. If playback is paused,
select **Play audio**. If the receiver reports overload, lower RX gain.

The receiver decodes Band III Mode I in-process from the same USRP capture as
the spectrum. It requires SciPy and Numba for RF decoding. MP2 uses
`libmpg123.so.0`; DAB+ uses `libfdk-aac.so.2` and `libfec.so.0` for AAC and
Reed–Solomon respectively. On Ubuntu these are available as `libmpg123-0t64`,
`libfdk-aac2` and `libfec0`. Missing audio libraries disable the corresponding
stations but do not prevent ensemble discovery. Rebuild the frontend and
restart the receiver after upgrading.

**Now Playing** shows artist and title when broadcast as DL Plus tags, or the
station's plain Dynamic Label text otherwise. The DAB card shows the
selected station's broadcast SPI logo once it arrives; this can take several
minutes as the ensemble rotates its data. No artwork is downloaded from the
internet. Timed slideshows and other transmission modes are not supported. For raw
DAB baseband, choose **IQ** with a **1,640 kHz** filter to stream at **2.048 MS/s**. See the
[DAB implementation and verification notes](docs/dab.md).

## Browse receiver output

Select **Output** to open the log alongside the spectrum. On narrow screens, it appears below the plots. Search across pager messages, ACARS messages, telemetry packets, and Air Band Monitor recordings, or select a type to narrow the results. The log uses UTC and has a time-range filter. Select a row to read it below the log.

The sidebar tabs switch between **Output**, **Channel**, and **Bookmarks**. Use Left and Right Arrow to switch tabs from the keyboard. On wider screens, drag the divider to resize the sidebar, or focus it and press Left or Right Arrow. The dashboard remembers the width in this browser.

- Pager search includes message text and capcode. Tone-only pages are hidden by default. Enable **Show tone-only pages** in **All** or **Pager** to include them. ACARS search includes flight, registration, and decoded fields. In ACARS, you can group by aircraft and expand **Raw text** for received blocks and retries.
- To replay an airband recording, select it and choose **Play recording**. Use the player below the workspace to seek or pause. The reading pane shows the machine transcript and its status when available.
- **Pause updates** holds the list while reception continues. Select **Show new items** or **Resume updates** to catch up. The receiver keeps only its recent in-memory buffers, which reset when it restarts.

## Signal bookmarks

Use **Bookmark signal** on the spectrum to select a signal without retuning:
click its centre or drag across its width, then adjust the shaded band's
centre and edge markers. The frequency and bandwidth fields stay in sync
with the markers. Add a title, modulation, tag and notes, then save. Manual
entry remains available in the **Bookmarks** panel; Escape cancels selection
and restores ordinary chart gestures.

Each bookmark fits in one row with its title, frequency, and **+ Channel**, **Edit**
and **Delete** actions. Expand the row to see its notes, bandwidth, modulation and tag.
**+ Channel** starts the saved signal in its own tab or opens its existing tab.
If the signal is outside the current capture, the receiver adjusts the view
to include it and the running channels. A single bookmark flag on the plot
also opens the bookmark's channel.

While the panel is open, visible bookmarked frequencies are flagged on the
spectrum. Flags follow the displayed trace and are arranged to avoid label
overlap; dense groups remain accessible without covering one another.

Bookmarks are stored by the receiver server, survive restarts and are
shared with AI clients—not kept in browser storage. The default database is
`~/.local/share/usrp-spectrum-analyser/bookmarks.sqlite3` (or under
`$XDG_DATA_HOME`). Override it with `--bookmarks-file PATH`; use
`--bookmarks-file :memory:` for a disposable demo.

**Local AI/API access:** the analyser already exposes receiver status and
controls. Bookmark CRUD and explicit recall are available under
`/api/bookmarks`; AI-added entries appear in the open panel, and recall also
navigates an already-open dashboard. See [API routes, schemas and examples](docs/api.md).
No authentication or remote access is added: the server stays on loopback.

The interaction follows established SDR conventions: Gqrx documents a
[shaded passband with draggable edges](https://www.gqrx.dk/doc/practical-tricks-and-tips),
and its [bookmark table](https://github.com/gqrx-sdr/gqrx/blob/master/src/qtgui/bookmarkstablemodel.cpp)
includes frequency, name, modulation, bandwidth and tag. This analyser uses
those interaction ideas for annotation, not Gqrx demodulation or file-format
compatibility. Existing bookmark databases retain their records when the
new fields are added.

## Autonomous spectrum survey

Open **Survey** in the receiver toolbar and choose a frequency range. Start with
the default review mode to inspect candidate evidence, or enable automatic
bookmarks for verified RF signals. The survey checks signals one at a time with
physical LO retunes and reports detected mirrors, verified frequencies and
unresolved observations. Verified results can run a decoder trial, save a
bookmark, or open a saved channel once the survey is paused or complete.

Survey progress is stored alongside bookmarks and can be resumed after a
restart. Manual tuning, gain, antenna or channel changes pause the survey.
[Survey API and coverage report](docs/api.md#autonomous-survey) ·
[Codex survey skill](skills/b210-survey/SKILL.md)

## Receiver options

- The default paired plan uses 208 hops at 56 MS/s. Use `--hop-plan uniform` to select the 311-hop plan. [Measured performance](docs/firmware-build.md#measured-performance)
- `--gain DB` sets the starting RX gain (default 35 dB). Use the **RX gain** slider to adjust it while receiving. In unified mode, the readout shows the selected row’s analog stage indices and nominal gains at 2.3 GHz as you move the slider. With the ordinary UHD sweep, try `--rate 40` or `--rate 20` if USB reception is unstable. FPGA sweeping and continuous capture require the default `--rate 56` setting.
- With `--fpga-band-sweep`, the status beside **RX gain** reads the active AD9361 chain’s detectors during both sweeps and continuous capture. It shows a level warning for the small ADC or front-end thresholds, and an overload for the large thresholds or digital saturation. Peak flags can stay set until the gain changes or the detectors reset. A warning during a sweep applies to the receiver across its hops.
- `--gain-table stock` uses UHD’s band-specific tables and is the default. `--gain-table unified` uses UHD’s existing 1.3–4 GHz table across the sweep. It requires the [FPGA sweep image](#unified-gain-table) and works with stock UHD.
- The default UHD USB receive queue uses 512 buffers (`num_recv_frames=512`). Use `--device ARGS` to supply custom UHD device arguments.

## Unified gain table

Use stock UHD with the bundled sweep image.

```sh
python3 -m src.spectrum.backend --antenna TX/RX --fpga-band-sweep --gain-table unified
```

The FPGA supplies the 1.3–4 GHz AD9361 table whenever UHD loads a gain table. UHD still selects the RF input and gain index and runs calibration. Omit `--gain-table unified` to use stock tables.

## Develop and test the frontend

Start the Python demo or live receiver in one terminal, then run `npm run dev` in another and open the URL Vite prints. Vite proxies `/api/` to `http://127.0.0.1:8000`. If you start Python with another `--port`, set `SPECTRUM_API_URL=http://127.0.0.1:<port>` in the Vite process environment. The API is available for development before the first frontend build.

| Command | Purpose |
| --- | --- |
| `npm ci` | Install the locked frontend dependencies. |
| `npm run dev` | Develop with React Fast Refresh and the receiver API proxy. |
| `npm run build` | Build the assets served by Python. |
| `npm run preview` | Preview the build through Vite with the same API proxy. |
| `npm run lint` | Check JavaScript, JSX and React hook dependencies. |
| `npm test` | Test range logic, binary trace decoding, trace selection and bookmark flag placement. |
| `python3 -m unittest discover -s src/spectrum/backend/tests -p 'test_*.py' -v` | Test bookmarks, HTTP operations, sweep planning and channel demodulation without a radio. |
| `npx playwright install chromium` | Install Chromium for the browser tests. |
| `npm run test:browser` | Test a fresh production build after running `npm run build`. The suite uses SciPy for channel playback tests and starts its own Python demo with an isolated in-memory bookmark database on port 18742. |

Set `SPECTRUM_BROWSER_PATH` when running the browser tests to use a compatible local Chromium executable.

### Follow the data

- [src/spectrum/frontend](src/spectrum/frontend) contains the React dashboard and its tests. [src/spectrum/backend](src/spectrum/backend) contains the Python receiver service and its tests. [src/firmware](src/firmware) contains the FPGA project.
- [main.jsx](src/spectrum/frontend/src/main.jsx) mounts React and offers a reload if rendering fails. [Dashboard.jsx](src/spectrum/frontend/src/Dashboard.jsx) assembles the page, owns the visible frequency range, and connects the controls to the receiver.
- [useSweep.js](src/spectrum/frontend/src/useSweep.js) polls for sweep metadata and reads the matching binary payload through [receiverApi.js](src/spectrum/frontend/src/receiverApi.js). [spectrumData.js](src/spectrum/frontend/src/spectrumData.js) decodes detail bins and picks the display resolution. [sweepHistory.js](src/spectrum/frontend/src/sweepHistory.js) indexes and caches the rolling history used by both plots. [sweepHistoryStorage.js](src/spectrum/frontend/src/sweepHistoryStorage.js) handles IndexedDB reads and writes.
- [SpectrumPanel.jsx](src/spectrum/frontend/src/SpectrumPanel.jsx) owns the trace source and peak toggle. Its chart components handle pointer and keyboard input, then draw to canvas. [waterfallCanvas.js](src/spectrum/frontend/src/waterfallCanvas.js) projects the retained power readings onto the visible frequency range and applies the selected colors.
- [ChannelPanel.jsx](src/spectrum/frontend/src/ChannelPanel.jsx) renders the tuning controls and channel output, with stereo and RDS readings in [BroadcastDetails.jsx](src/spectrum/frontend/src/BroadcastDetails.jsx). [useChannelReceiver.js](src/spectrum/frontend/src/useChannelReceiver.js) manages channel edits and audio playback. [channelSettings.js](src/spectrum/frontend/src/channelSettings.js) defines the mode presets, converts form values and checks whether the channel fits the capture.
- Add a capture tool in [SpectrumPanel.jsx](src/spectrum/frontend/src/SpectrumPanel.jsx) or a receiver setting in [ReceiverControls.jsx](src/spectrum/frontend/src/ReceiverControls.jsx), where gain and averaging drafts are kept. Edit [dashboard.css](src/spectrum/frontend/src/dashboard.css) for layout and controls, or the chart renderers for colors and axes inside canvas.
- [backend/server.py](src/spectrum/backend/server.py) configures and starts the receiver service. Make API changes in [receiverApi.js](src/spectrum/frontend/src/receiverApi.js) and the corresponding handlers in [dashboard_http.py](src/spectrum/backend/dashboard_http.py). [sweep.py](src/spectrum/backend/sweep.py) runs acquisition and publishes frames using the capture geometry in [sweep_plan.py](src/spectrum/backend/sweep_plan.py) and the live or demo capture in [receiver.py](src/spectrum/backend/receiver.py).
- [demodulation.py](src/spectrum/backend/demodulation.py) is the receiver’s entry point for streaming channel DSP. [demodulators/](src/spectrum/backend/demodulators) contains shared filters and individual demodulation modes, with separate packages for Orbit LN and broadcast FM RDS decoding.

For example, scrolling in the waterfall updates the visible band immediately. [useFocusRequest.js](src/spectrum/frontend/src/useFocusRequest.js) waits for the wheel gesture to settle and posts the new band. When polling receives a matching capture, React updates the trace and the waterfall adds a row. On reload, the initial range comes from the Python receiver's current focus. The dashboard stores the sidebar width in the browser.

### Migration checks

| Feature | Verification |
| --- | --- |
| Root URL, query string, refresh, static assets and API proxy | Python production server, Vite development and Vite preview. |
| Spectrum zoom, pan, selection, hover, reset and freeze | Browser tests with the Python demo. |
| Panel resize, waterfall color scale, keyboard controls, desktop and phone layouts | Browser tests and comparison with the original demo. |
| Gain, unified stage readout, FFT average validation and retry | Live B210 gain and FFT-average changes, plus browser fixtures for validation and failure recovery. |
| Peak hold, image rejection, Raw A/B/C and continuous capture | Live B210 image-set capture, band selection, continuous capture and freeze, plus fixtures and binary decoding tests. |
| Empty sweep, connection recovery and overlapping or failed focus commands | Browser tests with receiver fixtures. |

The dashboard now keeps invalid or failed FFT edits available for correction, reports connection and command errors, and supports keyboard operation on both chart axes. The demo uses simulated data and hides hardware-only controls. Hardware verification used the connected B210 with its configured FPGA image and unified gain table, then restored the original gain, averages, focus and image-rejection settings. Live verification covered that receiver profile.

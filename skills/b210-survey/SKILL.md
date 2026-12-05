---
name: b210-survey
description: Run and review receive-only spectrum surveys in the USRP Spectrum Analyser B210 project. Use for autonomous signal discovery, physical LO mirror checks, demodulator trials, and evidence-backed bookmarks through the running receiver API.
---

# B210 spectrum survey

Use the running application's loopback API, usually `http://127.0.0.1:8000`. Run HTTP calls from the receiver host or an authorized connection to its loopback service. The application owns UHD and serializes RF acquisition. Use the receiver's survey API for this workflow.

1. Read `GET /api/survey`. Resume or monitor a matching run when possible. On a new run, send `POST /api/survey` with `{"action":"start"}` for 70 MHz–6 GHz, or include `low_hz` and `high_hz` for a band. Supply `save_bookmarks:true` when the user asks for automatic bookmarks. The default run is for review. A receiver conflict means active channels or Air Band Monitor need the user's receiver time.
2. Poll status through completion. Use `GET /api/survey/report?coverage=0&limit=100` for decisions and follow `next_after` with `after`. Use `coverage=1` for hop coverage, receive settings, overload gaps, and dense hops that exceeded the candidate limit. During a run, `{"action":"prioritize","candidate_id":123}` moves a pending candidate forward. Preserve the run ID for follow-up.
3. Treat `verified` as evidence that the signal stayed at a fixed absolute frequency across distinct physical LO settings. `mirror` includes the likely parent. `unresolved` includes incomplete retune evidence, conflicting observations, or short-lived activity. A decoded signal can also be an image. Require the server's verified RF verdict before saving a bookmark.
4. Check the candidate's frequency, occupied width, SNR, and existing decoder evidence. If needed, queue `{"action":"try_decoder","candidate_id":123,"mode":"telemetry"}`. Supported probes are `wfm_stereo`, `dab`, `acars`, `telemetry`, `zigbee_100k`, `fsk_4800`, `fsk_2000`, and `ramses`. Optional integer `frequency_hz` selects an appropriate channel centre near the measured signal. Resume a paused run when it is ready to collect the trial. A trial that ends without positive evidence leaves the modulation unknown. For a genuinely new mode, use a verified candidate's bounded IQ capture through the application's normal channel API to develop and replay-test a decoder when that work is in scope.
5. Save approved verified candidates with `{"action":"save","candidate_id":123}`. The app picks a validated decoder preset when there is evidence and uses IQ for unknown signals. Collect the report, including verified count, mirror parents, unresolved candidates and range or overload gaps. Describe protocol or station identity only to the level the observed evidence supports.

The survey uses the same radio as the manual dashboard. Tuning, changing gain or antenna, or starting a channel hands control back to the operator and pauses the survey. A server restart preserves the queue in a paused state. Resume with the original capture settings. The demo and live receiver should use separate bookmark databases.

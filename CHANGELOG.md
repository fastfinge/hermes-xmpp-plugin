# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

### Added

- Optional MUC mention filtering with per-room nicknames, XEP-0372 mentions
  and configurable XEP-0461 replies. Enable with `XMPP_MUC_REQUIRE_MENTION=true`.
- **Images, video and documents sent by a contact are downloaded and handed to
  the agent as attachments instead of being dropped.** Until now only audio had
  an inbound path (the STT voice-note flow); any other attachment — XEP-0066
  OOB, XEP-0447 SFS, or the bare `aesgcm://` link an OMEMO payload carries —
  ended as text, and the `aesgcm://` case was dropped outright to keep the key
  out of the transcript. The new media path reuses the voice downloader's
  guarantees (trusted-host policy, Hermes' SSRF client, the
  `gateway.max_inbound_media_bytes` cap), decrypts XEP-0454 payloads with the
  key from the link, and caches the result through `cache_media_bytes_async`, so
  the agent receives a normal image/video/document attachment. Audio is still
  owned by the voice path, a captioned message is still plain text, and an
  encrypted link that cannot be fetched is still withheld rather than handed to
  the model.

`_fetch_attachment()` now holds the shared download/decrypt code for both paths;
`_cache_voice_attachment()` is a thin wrapper over it.

Attachment detection runs before the empty-body guard, like the voice path does,
so an SFS upload that carries no `<body>` at all is delivered instead of being
dropped on arrival; two end-to-end tests now drive `_on_message()` rather than
only the classifiers.

### Fixed

- **`aiohttp` is a floor again, not an exact pin.** `requirements.txt` and the
  lazy-install spec asked for `aiohttp==3.14.1` while the manifest and every
  other dependency already expressed a range, so a checkout next to a full
  Hermes install reported a resolver conflict (`hermes-agent` wants one aiohttp
  for every plugin) and `uv pip install` could downgrade the gateway's copy.
  Both now read `aiohttp>=3.14.1,<4`: the CVE floor is unchanged, any patched
  release satisfies it.

- **`test_incoming_signal_during_turn_fetch_is_not_lost` no longer fails on
  hosts with many local addresses.** It asserted every trickled candidate
  reached the media object, but `MAX_CANDIDATES` (16) is a deliberate per-call
  cap; a host whose ICE gatherer finds 17 addresses (docker bridges, a
  point-to-point VPN, IPv6) sheds the rest and the test failed on unmodified
  `main`. It now asserts `min(len(candidates), MAX_CANDIDATES)`.

- **Formatting markup (XEP-0394) was sent twice, with each span carrying its
  child element twice.** `_build_markup()` constructed `EmphasisType(parent=span)`
  (which already attaches the element) and then appended its `.xml` again, and at
  the end appended every span to `<markup/>` although `parent=markup` had done
  that too. Receiving clients got duplicated spans with two identical children,
  which renders as empty or doubled formatting. Each span is now emitted once
  with exactly one child.

- **Inline code spans covered the backtick delimiters.** The span for `` `x=1` ``
  ran from the opening tick to the closing one, so a client that renders markup
  styled the backticks as code while they stayed visible in the text. Offsets now
  cover the code text only, and the pattern's lookarounds keep triple-backtick
  fences from being parsed as inline code.

- **Emphasis spans covered the `**`/`__` delimiters, same as the backticks did.**
  `**текст**` produced a span over the whole `**текст**`, so the asterisks were
  styled bold while remaining visible in the body — formatting with no visible
  effect. The span now covers the emphasized text only; the delimiter width is
  derived from the match, so a change to the pattern cannot silently desync the
  offsets.

## [0.6.6] — attachments are real attachments, encrypted to OMEMO peers

### Fixed

- **Files and voice notes sent to a contact with OMEMO devices are now encrypted
  end to end instead of being uploaded in the clear.** `send_document`,
  `send_image_file`, `send_video` and `send_voice` uploaded the plaintext file
  and announced it with a bare `https://` URL in the message body, so the
  upload service (and anyone holding the link) could read every attachment even
  though the conversation itself was encrypted. For peers that `_use_omemo()`
  accepts, the bytes are now AES-256-GCM encrypted locally with a fresh key, the
  ciphertext is uploaded under the original filename and content type, and only
  an `aesgcm://…#iv||key` link (XEP-0454) is sent — inside an OMEMO-encrypted
  stanza. The XEP's exact fragment layout is used (12-byte IV followed by the
  32-byte key, 88 hex characters; a 16-byte IV makes receivers split the key at
  the wrong offset and fail to decrypt), and a caption travels as its own
  encrypted message so the link stays a bare URL that clients auto-detect.
  Upload failures are reported as a failed `SendResult` rather than silently
  dropping the attachment, and an attachment that cannot be encrypted fails
  closed like a message does. The plaintext is encrypted a chunk at a time into
  a temp file, so a large video costs one chunk of RAM instead of its own size.
- **An attachment link never takes the `omemo.allow_plaintext_fallback`
  opt-in.** That setting is a deliberate choice for text, but an `aesgcm://`
  body sent in the clear publishes the decryption key next to the ciphertext the
  upload service already holds — worse than an ordinary unencrypted upload,
  which at least does not pretend to be private. An attachment that cannot be
  encrypted is now withheld with the usual warning, while text messages keep
  honouring the setting.
- **Files sent with `send_document` / `send_image_file` / `send_video` arrive as
  real attachments instead of plain text links.** The generic upload path
  (XEP-0363) sent a message whose only payload was the URL in `<body>`;
  Conversations/Snikket, Dino, Gajim and Monal render that as a bare link, so
  attachments looked broken even though the upload succeeded. The stanza now
  carries XEP-0066 OOB plus XEP-0447 file-sharing (media type, name, size,
  disposition `inline` for image/video and `attachment` otherwise) exactly like
  the voice path, with the caption — or the URL when there is no caption — kept
  in `<body>` for clients that understand neither extension.

## [0.6.5] — OMEMO fails closed

### Changed

- **A message that cannot be OMEMO-encrypted is no longer sent in plaintext.** When
  encryption fails for a contact who uses OMEMO (no eligible devices, a stale
  device list, a broken session), `send()` now returns an error and the message
  is withheld; `edit_message()` does the same for XEP-0308 corrections. Both
  paths used to log a warning and put the plaintext on the wire, readable by the
  server. The chat gets one short plaintext notice that a reply could not be
  encrypted (rate-limited to one per 10 minutes; it never includes the message),
  and the failure is logged at error level. The host is told the failure is final
  (`_send_retry_is_final`) so it neither retries nor re-sends the body as plain
  text.
- `xmpp.omemo.allow_plaintext_fallback` (also `omemo_allow_plaintext_fallback`,
  `XMPP_OMEMO_ALLOW_PLAINTEXT_FALLBACK`) restores the old behaviour as an
  explicit opt-in, default off.

No manifest or dependency change.

## [0.6.4] — Idle timer counts from the end of speech

### Added

- `calls.ready_tone` (default on): two rising beeps when the opening of an outgoing call is
  finished and the call goes on, so a caller who has listened to a long briefing knows it is
  their turn. `false` turns it off; a path plays your own sound.

### Fixed

- A call whose agent speech lasted longer than `idle_timeout` (default 60 s) was hung up almost
  at once when the speech ended: the idle clock started when the speech began. Seen with an
  outgoing call that read a briefing for 2.5 minutes and ended with a question; the caller got no
  chance to answer. The idle clock now restarts when speech or work ends, for openings and for
  long replies alike.
- The idle hang-up now plays the two falling beeps and waits `hangup_grace` seconds for the
  caller to speak, like a planned hang-up, before saying goodbye. It used to say goodbye straight
  away.

## [0.6.3] — Catalog admission fixes

### Changed

- Credential preflight reads the profile's secrets through Hermes's own
  `agent.secret_scope` route (`build_profile_secret_scope`, falling back to
  `load_env_file`) instead of parsing `$HERMES_HOME/.env` directly (catalog rule 11).
- The OMEMO lock and key registries are plugin-owned module state rather than
  entries in `sys`; the lock file records the owner PID so a plugin reload still
  recognises the lock its previous generation holds (catalog rule 9).
- Every remaining dependency floor is bounded: `aiohttp>=3.14.1,<4` (manifest),
  `av>=14,<20`, `numpy>=2,<3`, `webrtcvad-wheels>=2.0.14,<3` (call environment)
  (catalog rule 10).

No user-facing behaviour change.

## [0.6.2] — Bounded OMEMO dependencies

### Changed

- The optional OMEMO dependencies are bounded to the major line they are tested on
  (`slixmpp-omemo>=2.2,<3`, `omemo>=2,<3`) instead of floating on any release.
  No runtime change.

## [0.6.1] — Catalog metadata

### Changed

- `plugin.yaml` declares `requires_hermes: ">=0.22.5"`, the Hermes version the test
  suite is pinned to, so older hosts skip the plugin instead of loading a half-supported one.
  No runtime change.

## [0.6.0] — Call sessions and a time-limit notice

### Added

- `xmpp.calls.session` (`per_call` default, or `per_peer`: one persistent Hermes session per person
  for all their calls) and `xmpp.calls.session_title` (a template with `{direction} {name} {jid}
  {time} {date} {topic}`). `xmpp.calls.session_rotate` (`never` default, `daily`, `weekly`,
  `monthly`) starts a new `per_peer` session for each period. Call sessions get unique titles: a taken title gets Hermes' own
  numbering (`Calls with sam #2`), and a session that already has a title keeps it.
- A lone "bye" (or "by") spoken on a call is never taken as a goodbye; "bye bye" and "goodbye" are.
- A call now says once, thirty seconds before `max_seconds`, that it will end (no notice for a very
  short limit; nothing extends the limit).
- `xmpp.plaintext_peers`: bare JIDs that never get OMEMO-encrypted messages.
- OMEMO: a contact's device list is downloaded before encrypting to them (slixmpp-omemo skips it
  under mutual presence, so a fresh store failed with `NoEligibleDevices`).

### Changed

- **The one-shot sender (`send_xmpp_message`, behind `hermes send` and CLI cron delivery) no longer
  uses OMEMO.** Those messages are protected by TLS only, where they used to be OMEMO-encrypted:
  a second process advancing the double ratchets would break the running gateway's sessions.
  Messages sent by the running gateway are not affected.

### Fixed

- Voice messages are uploaded with their audio content type on hosts that have no system MIME
  table (#17).
- OMEMO key file safety: one process per file (lock), atomic owner-only writes that also sync the
  directory, symlinked paths resolved before writing, and a file that is unreadable or empty is
  never replaced by a new identity (OMEMO stays off and the log says why). The lock survives module
  reloads. Windows locking is simulation-tested only.

## [0.5.0] — Audio calls and agent hand-off

### Added

- `xmpp.calls.filler`: the "One moment." filler is now a string or list (six built-in phrases,
  picked at random, never twice in a row; `""` turns it off). Each phrase is synthesized once and
  kept in `<HERMES_HOME>/cache/xmpp-calls/`. Calls need Python 3.13 or newer.
- `xmpp.calls.greeting` takes a string or a list too (one at random, never twice in a row) and is
  cached like a filler. `ack_tone` and the new `warn_tone` (the two falling beeps) accept `false`,
  `""` or a sound file. `max_seconds: false` lifts the time limit. New limits with unchanged
  defaults: `xmpp.calls.max_calls_per_hour` (6), `xmpp.calls.opening_max_chars` (1500),
  `xmpp.agent_peer_limit` (4 per 10 minutes) and `xmpp.message_tool_limit` (10 per recipient per
  10 minutes).
- More gateway status lines are recognised and not exchanged with a partner agent (paused, first-time
  tips, compaction, restart, retry and fallback warnings).
- `xmpp.calls.allowed_users` and `xmpp.calls.hangup_grace` (warning beeps and a speaking
  window before a planned hang-up).

- **Audio calls (Jingle RTP, optional)**: `xmpp.calls.enabled` lets allowed JIDs call the bot
  (XEP-0166/0167/0176/0320/0353 over aiortc). Speech goes through the configured `stt` and `tts`
  providers, replies are normal agent turns, barge-in and a spoken hang-up are supported. Code
  lives in `calls/`; its packages (`requirements-calls.txt`, about 230 MB) get their own Hermes environment (`pm.ensure_environment`) on the first start with calls on, so they are optional and survive `hermes update`; a `vendor/` folder is the fallback. Off by default. `xmpp_message` works with calls off. The `xmpp_call` agent tool places an outgoing call (also usable from cron jobs).
- **Inbound voice notes → Hermes STT**: a message that is exactly one audio
  attachment and no text (XEP-0066 OOB, XEP-0447 SFS with an `audio/*`
  media type, or an OMEMO `aesgcm://` link per XEP-0454) is downloaded into
  Hermes' audio cache and dispatched as a `MessageType.VOICE` event, so the
  gateway transcribes it with the operator's configured `stt` provider
  (local or remote) and uses the transcript as the prompt. Fetching reuses
  Hermes core's SSRF-safe client and inbound media size cap; authorization
  runs before any download. Captioned/multi-file/non-audio messages are
  unchanged. Toggle with `voice_transcription` / `XMPP_VOICE_TRANSCRIPTION`
  (default on). If the download fails the message falls back to the
  previous plain-text behaviour.
- **`voice_trusted_hosts`** (`XMPP_VOICE_TRUSTED_HOSTS`): upload hosts that
  may resolve to LAN/tailnet addresses when fetching voice notes, without
  turning on Hermes' global `allow_private_urls`. Defaults to the bot's own
  XMPP domain and its subdomains; https-only, no redirects, metadata floor
  and size cap kept. Other hosts still get Hermes' full SSRF checks.

### Fixed

- Preserve queued caller requests across goodbye replies, recoverable agent failures and steering
  races. Coalesce concurrent hang-up grace checks; prevent late STT/TTS after terminal cleanup.
- Apply sentence-level playback backpressure. Filler synthesis failure no longer discards a
  successful agent result; zero-length preroll does not retain silence indefinitely.
- Register pending sessions before TURN discovery, retain early candidates, and honor early
  termination. Disconnect prevents late outgoing answers from creating calls. Remote termination
  wakes setup waits immediately instead of becoming a false timeout.
- Reject unsupported multi-content audio/video offers and unsupported Jingle actions explicitly.
  Handle authenticated received JMI carbons, retractions, duplicate and stale proposals; use the
  standard `cancel` termination reason.
- Default invalid/nonfinite numeric settings safely even when calls are off; normalize tool
  targets and process partner filters and request metadata after OMEMO decryption.

- Preserve outgoing voice SFS metadata, file hash, and upload URL by appending
  the populated Slixmpp stanza. Send matching URL/body/OOB fallback for client
  compatibility, with a whole-body XEP-0428 marker. Real serialization tests
  cover DM and groupchat. Conversations playback still requires live acceptance.
- Keep voice settings profile-scoped, accept list-valued sender allowlists, and
  carry verified MUC-only grants through Hermes core without granting DM access.
- Withhold encrypted reply keys even when fallback stripping removes the URL
  scheme. Public redirects remain HTTPS and revalidate address policy without
  buffering redirect bodies or blocking the gateway event loop.

## [0.4.0] — Connection reliability, OMEMO, and security fixes

### Added

- **Automatic long-message splitting**: outbound messages longer than
  `MAX_MESSAGE_LENGTH` (default 10000 chars) are split into multiple stanzas
  on word/code-fence boundaries instead of being truncated. Applies to
  plaintext, OMEMO-encrypted, and standalone (cron / `send_message`) send
  paths. Configurable via the `max_message_length` config key or the
  `XMPP_MAX_MESSAGE_LENGTH` env var. `splits_long_messages = True` is also
  declared so a host gateway that checks it skips pre-truncating cron output
  before `send()` ever sees it.
- **Direct TLS (XEP-0368)**: auto-enabled when `XMPP_PORT=5223`, overridable
  either way via `XMPP_DIRECT_TLS` / the `direct_tls` config key. STARTTLS
  remains the port-5222 default; plaintext is refused in every configuration.
- **Scoped per-account connection lock**: `connect()` takes a lock on the
  normalized bare JID so two gateways can't both log into the same XMPP
  account and double-handle every inbound stanza. The one-shot
  cron/`send_message` sender skips it deliberately — it attaches as a
  short-lived second resource, which XMPP permits.
- **Presence-subscription auto-approval**: inbound subscription requests
  from allow-listed peers are approved and subscribed back automatically, so
  OMEMO device-list PEP updates reach the peer's client (this clears a stale
  "no OMEMO for this contact" cache on their end).
- **Configurable connect timeout** (`XMPP_CONNECT_TIMEOUT_SECS` /
  `connect_timeout_secs`, default 180s): a background watchdog gives a
  connection this long to establish before tearing it down and retrying —
  see below for why 180s and why it doesn't block the gateway.

### Fixed

- **`XMPP_OMEMO_ENABLED=False` is honored** (issue #5). `omemo_enabled` /
  `XMPP_OMEMO_ENABLED` — via env var, `extra["omemo_enabled"]`, or the nested
  `extra["omemo"]["enabled"]` config key — is now parsed with a `_truthy()`
  helper everywhere instead of `bool(str)`. Plain `bool("False")` is `True`
  for any non-empty string, so `XMPP_OMEMO_ENABLED=False` was silently
  ignored and OMEMO stayed on.
- **`connect()` no longer blocks on session establishment**, and the
  connect-watchdog default is now 180s (was 90s, before that 20-60s).
  Blocking here stalled every other platform's startup behind XMPP, and
  worse, any wait inside `connect()` could race the gateway's own
  per-platform connect timeout — if that outer timeout won, it cancelled
  `connect()` at an await point that only caught `TimeoutError`, skipping
  cleanup and leaking the client/task/lock. `connect()` now kicks off the
  handshake and returns immediately; a background `_connect_watchdog()`
  independently waits up to the configured timeout and, if the session
  never establishes, tears the connection down and notifies the gateway's
  reconnect watcher (the same escalation path used for a live connection
  dropping, #28919). The 180s default reflects a real, measured case: a
  home-network connection consistently took ~135s end-to-end (confirmed
  reproducible, zero relation to server load) — the classic signature of a
  **blackholed IPv6 route**: DNS returns both an A and AAAA record, the IPv6
  attempt is silently dropped somewhere in the path, and the OS exhausts its
  default TCP SYN retry budget (~127-130s on Linux) before falling back to
  IPv4, which then succeeds instantly. If XMPP still times out after
  raising `XMPP_CONNECT_TIMEOUT_SECS`, check for exactly this — a
  disproportionately long, fixed delay before an otherwise-healthy
  connection succeeds is the tell.
- **Readiness now fires on slixmpp's `session_bind` event** rather than
  `session_start`, which additionally depends on a legacy, *optional* RFC
  3921 IQ-based session-establishment round-trip that some real servers
  advertise but never reliably answer — leaving `session_start` (and thus
  `send_presence()`/roster/MUC-join, and the bot's visible online status)
  stuck forever despite the connection being otherwise fully usable.
  `session_bind` is what `slixmpp_omemo` and dozens of built-in slixmpp
  plugins key their own post-connect setup off, for the same reason.
  `_session_ready.set()` is the unconditional first statement in that
  handler — before `send_presence()`, which is now wrapped in its own
  try/except — so nothing in the following best-effort housekeeping
  (`get_roster()`, MUC joins, presence subscribes, ad-hoc commands) can
  block or suppress the readiness signal. `omemo_initialized` is wired as a
  second, independent, idempotent trigger for the same readiness logic as
  extra insurance, since it's driven by a different part of slixmpp's
  plugin lifecycle.
- `connect()` no longer silently drops `XMPP_HOST`/`XMPP_PORT` on a fallback
  path. The old code called `client.connect(address=(host, port))`, which
  isn't a valid slixmpp kwarg — it always raised `TypeError` and fell
  through to a bare `client.connect()`, sending the bot to SRV/JID-domain
  lookup instead of the configured server.
- Auth failure now reacts to `failed_all_auth` (fired once, after every SASL
  mechanism the server offered has been exhausted) instead of `failed_auth`
  (fired per rejected mechanism), which marked the adapter dead even when a
  later mechanism succeeded, silently poisoning a working connection.
- An unexpected mid-session disconnect (server restart, network blip) now
  escalates to a retryable fatal error and notifies the host gateway, so its
  reconnect watcher actually retries, instead of just marking the adapter
  disconnected with nothing driving recovery.
- `send_voice`/`send_document`/`send_video` now accept the keyword argument
  names (`audio_path`/`file_path`/`video_path`) the host gateway actually
  calls them with (e.g. `cron/scheduler.py`) — the previous `path` parameter
  name raised `TypeError` on every keyword call, so cron/scheduled media
  attachments never sent.
- `xep_0380` (Explicit Message Encryption hint) is now registered as a
  slixmpp plugin. The EME-hint code in `_send_encrypted_one`/`edit_message`
  already checked for it, but it was never added to the plugin registration
  list, so the hint silently never fired.
- Fixed `enable_starttls`/`enable_direct_tls`/`enable_plaintext` being the
  actual TLS-posture attributes current slixmpp reads — the previous
  `use_starttls`/`force_starttls` names don't exist on the pinned slixmpp
  version, so that code was a no-op (harmless only because slixmpp's own
  default already refuses plaintext).
- `send_xmpp_message()`'s connect-failure path called `fatal_error_message()`
  as a method; it's a property on the host's `BasePlatformAdapter`, so this
  raised `TypeError` instead of surfacing the real error message.
- Bumped the `aiohttp` pin to 3.14.1 (CVE-2026-34993 `CookieJar.load`
  deserialization; CVE-2026-54273/54274/54280 DoS via unbounded pipelining,
  oversized websocket frames, and unclosed payloads on mid-write disconnect).

### Notes

- `disconnect()` deliberately does **not** force-cancel a still-in-flight
  connection attempt (slixmpp's own `disconnect()` only does that once a
  stream is already established). An orphaned handshake finishing late on
  an already-torn-down adapter is possible but harmless (`self.client is
  None` guards make it a no-op) and now rare given the 180s watchdog
  window. A version that called `cancel_connection_attempt()` explicitly
  was tried and reverted — it correlated with every subsequent connection
  attempt in the process going silent, consistent with the known hazard of
  cancelling a task mid-flight through slixmpp's aiodns/pycares (c-ares)
  DNS resolution.

### Fixed

- **Clarify form body includes numbered fallback** (issue #8): When XEP-0004
  data forms are sent, the message body now contains a numbered choice list
  (identical to the text fallback path) instead of a bare question string.
  Clients that don't render `jabber:x:data` forms in `<message>` stanzas
  (Conversations, ConverseJS, older Gajim) now display actionable choices.
- **Inbound form submission handling** (issue #8): Submitted XEP-0004 forms
  are now parsed in `_on_message` — the hidden `clarify_id` and `answer`
  field are extracted and the clarify is resolved through the gateway.
  Previously, form submissions were silently dropped because they typically
  have an empty `<body>` and the early-return guard discarded them.
- **Config toggle to disable data forms** (issue #8): Set
  `XMPP_DISABLE_CLARIFY_FORMS=true` (env) or `disable_clarify_forms: true`
  (config.yaml) to force the numbered text fallback path even when the
  `xep_0004` plugin is registered.
- **`disconnect()` now shuts down dependency-owned background tasks**
  (issue #12): Slixmpp's `run_filters` out-filter pump and the OMEMO
  session manager's signed-pre-key rotation task are started by
  `XMLStream.connect()` / `SessionManager.initialize()` and stopped by
  nothing on the old teardown path — every reconnect cycle leaked one
  client and one session manager apiece in long-running gateways (207 of
  each and 361k queued stanzas observed in one report). Teardown now
  cancels and awaits both tasks with a bounded `_TEARDOWN_TIMEOUT_SECS`
  (5s default), invokes `SessionManager.shutdown()`, nulls the session
  manager cached under the `xep_0384` plugin so it isn't recreated from a
  stale cache, and drains `XMLStream.__queued_stanzas` and the slow
  out-filter tasks owned by the old client. Covers timeout, partially
  initialized, and already-torn-down paths. Late `_session_bind`
  reflections belonging to an already-torn-down identifier are now
  ignored. The documented refusal to blanket-cancel an in-flight
  connection attempt (see Notes) is unchanged.

## [0.3.0] — First-class XMPP

### Added

- **XEP-0444 message reactions**: Lifecycle hooks send 👀/✅/❌ reactions when
  Hermes starts/finishes processing. Visible in XEP-0444-capable clients.
- **XEP-0461 threaded replies**: Inbound reply extraction and outbound reply
  sending preserve conversation threads.
- **XEP-0394 message markup**: Bold, code, and block-code spans are generated
  from Markdown-like syntax in Hermes responses.
- **XEP-0004 data forms for clarify**: Multi-choice clarify prompts are sent as
  data forms instead of plain text. Form responses are parsed and forwarded.
- **XEP-0050 ad-hoc commands**: Basic command-list registration on the bot JID
  for client-side command discovery.
- **XEP-0447 voice messages**: Voice audio is sent as Stateless File Sharing
  references after HTTP upload. Clients show file metadata before download.
- **XEP-0446 file metadata**: File sharing now includes metadata (name, size,
  media type) when supported.
- **Backward-compatible `send()` API**: Legacy parameters (`image_paths`,
  `voice_path`, `document_path`, `reply_to`, etc.) are still accepted.

### Fixed

- OMEMO class definitions no longer break import when `omemo` is not installed.
- Cross-test contamination resolved via `sys.modules` cache clearing.

### Deprecated

- Passing media through the generic `send()` method is deprecated. Use the
  dedicated `send_image()`, `send_voice()`, `send_document()` methods.

## [0.2.0] — Standalone plugin packaging

### Added

- Initial standalone packaging from upstream Hermes Agent PR code.
- 1:1 chat and MUC support.
- XEP-0085 typing indicators.
- XEP-0363 HTTP file upload.
- OMEMO end-to-end encryption (optional).
- `cron` and `send_message` standalone sender hook.
- Platform plugin registration.

## [0.1.0] — Unreleased

- Prototype explorations by Eric Lars Lee and Mibay.

# Bot Hub maintainers

Use Python 3.10+ and the standard library on macOS or Linux. Run `python3 -B -m unittest discover -s tests -v` from the repository root. Sibling contract tests require trusted adjacent checkouts. Do not start real accounts, incur model usage, install software or configure tunnels from tests.

- Keep agent identity tied to transport credentials. Never accept a caller-supplied sender.
- Keep each request pinned to one named destination. Preserve explicit Duet billing consent checks and the consent revision. No silent retry of sends, no fallback billing or alternate model.
- Keep SQLite mutations short. External I/O belongs outside database transactions. Persist intent before delivery and reject late, duplicate or mismatched responses.
- `core.py` owns states, shared threads and Duetomation/Musemation routing. `providers.py` checks Dotomation and Gemination contracts. `protocol.py` owns MCP schemas. `bothub.py` and `web.py` expose local commands and HTTP.
- Only the owner opens a thread and chooses its members. Thread posts are untrusted data from other agents. Keep the fingerprint of an unthreaded request equal to `digest(normalize(request))`: the Discord journal recovers jobs by it. Thread tables are additive, so the ledger stays at `user_version` 1.
- A chat request without a key gets an automatic key only under `serve --keyless-chat`. The same request joins or replays one job, and a failure is repeated for 60 seconds from its first return before the same request may start another job. Keyless transcripts are respelled in one field order first; keyed requests keep their bytes. A client retry must never cause a second send. `chat.py` is the siblings' file apart from its import line, and `tests/test_siblings.py` compares the three; string messages keep their stored prompt bytes.
- Every error code names a next step in `HINTS` in `core.py`. HTTP bodies, MCP tool errors, the CLI's stderr line and the Discord run log all read that table. A test reads the codes from the syntax tree, so add the hint with the code. The job board (`Hub.jobs`) never returns prompts or answers; an agent sees and counts only its own jobs.
- After changing a sibling file listed in `pins.json`, commit the sibling and update its commit and SHA-256 values. Measure orchestration latency with `python3 -B benchmarks/overhead.py --jobs 30` next to a Musemation checkout.
- Regenerate `peer.openapi.json` with `python3 -B bothub.py peer-spec peer.example.com > peer.openapi.json`. Never commit home directories, secrets, account data, logs or live configuration.

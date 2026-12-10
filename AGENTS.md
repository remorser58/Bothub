# Bot Hub maintainers

Use Python 3.10+ and the standard library on macOS or Linux. Run `python3 -B -m unittest discover -s tests -v` from the repository root. Sibling contract tests require trusted adjacent checkouts. Do not start real accounts, incur model usage, install software or configure tunnels from tests.

- Keep agent identity tied to transport credentials. Never accept a caller-supplied sender.
- Keep each request pinned to one named destination. Preserve explicit Duet billing consent checks and the consent revision. No silent retry of sends, no fallback billing or alternate model.
- Keep SQLite mutations short. External I/O belongs outside database transactions. Persist intent before delivery and reject late, duplicate or mismatched responses.
- `core.py` owns states and Duetomation/Musemation routing. `providers.py` checks Dotomation and Gemination contracts. `protocol.py` owns MCP schemas. `bothub.py` and `web.py` expose local commands and HTTP.
- Regenerate `peer.openapi.json` with `python3 -B bothub.py peer-spec peer.example.com`. Never commit home directories, secrets, account data, logs or live configuration.

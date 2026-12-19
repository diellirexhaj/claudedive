# Security policy

ClaudeDive gives an AI model control of a real Windows desktop, so security
problems matter. Thank you for taking the time to report them responsibly.

## How to report a vulnerability

**Please do not open a public issue for security problems.**

Report privately through GitHub:

1. Go to the repository's **Security** tab.
2. Click **Report a vulnerability** (GitHub private vulnerability reporting).
3. Describe the problem, the steps to reproduce it, and the impact.

This creates a private security advisory that only the maintainers can see.
We aim to acknowledge reports within 7 days and will keep you updated while we
work on a fix. With your permission we will credit you in the advisory.

Please do not include real personal data, credentials or screenshots of your
own desktop in a report; synthetic examples are enough.

## Supported versions

ClaudeDive is experimental. Only the latest release on the `main` branch
receives security fixes.

| Version | Supported |
| --- | --- |
| 0.1.x | Yes |

## In scope

Problems in this repository's code, for example:

- Ways for on-screen content, a web page or a file to make the agent perform a
  risky action **without** the Allow / Deny confirmation (bypassing the risk
  classifier or the confirmation flow).
- Getting the agent to type a password, card number or one-time code despite
  the refusal rule.
- Stop controls (Esc Esc, Stop button, hotkey, "Claude, stop") or the
  user-takeover pause failing to stop or pause the agent.
- The Claude Code session gaining access to tools beyond the ClaudeDive MCP
  tools (shell, file system, web, other MCP servers).
- The local control channel accepting requests without the correct token,
  listening on anything other than 127.0.0.1, or leaking the token.
- ClaudeDive windows (such as the confirmation card) appearing in screenshots
  sent to the model.
- Audio, screenshots or transcripts being written to disk or sent anywhere
  other than described in [docs/PRIVACY.md](docs/PRIVACY.md).
- Unsafe handling of downloaded files (the speech model), path traversal, or
  code execution from settings files.
- Secrets or personal data committed to this repository.

## Out of scope

- The general fact that language models can be misled by prompt injection,
  without a concrete bypass of one of ClaudeDive's safeguards. (Concrete,
  reproducible bypasses **are** in scope; see above.)
- The model making an ordinary mistake inside a step you allowed.
- Vulnerabilities in Claude Code, the Claude service, Windows, Python, Qt, Vosk
  or other third-party components. Please report those to their maintainers
  (for Claude Code, through Anthropic's own disclosure process).
- Attacks that require malware already running as the same Windows user.
- Behaviour after you turned off `confirm_risky`.

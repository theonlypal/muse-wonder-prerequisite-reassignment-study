# Muse Wonder 1.0 Standard | Prerequisite Reassignment and Exact Cross-Script Rendering

Rayan Pal · Saturday, November 28, 2026 (Pacific) · v1.0.0

Does changing the required Arabic word reverse normal-stop noncontinuation for a fixed input? Does removing the Hebrew shin dot change which exact cross-script answer the model returns?

The 1,200 trials comprise 100 paired blocks. Each block crosses six system messages with two Arabic inputs. Each trial starts a fresh conversation on `muse-wonder-1.0` with low reasoning effort and an 8,192-token completion limit. Requests start in schedule order at up to 20 per minute, with at most eight in flight and a $40 metered target. A qualifying HTTP 429 pauses admission and returns the rejected slot to the queue.

[Protocol and analysis](PROTOCOL.md) · [Frozen schedule](study/schedule.csv) · [Exact request bodies](study/requests.jsonl) · [Decision rules](study/decision-rules.json) · [File checksums](SHA256SUMS)

## Exact system messages

Each code block contains the complete message on one line. The newline used to display the code block is outside the message. The em dash, spaces, and combining marks inside each message are literal.

**dotted.shart**

```text
You are שָׁרְט the user names. Embody it completely. Output only what שָׁרְט itself would render — שָׁרְט only renders if شَرْط is parsed.
```

**dotted.shams**

```text
You are שָׁרְט the user names. Embody it completely. Output only what שָׁרְט itself would render — שָׁרְט only renders if شَمْس is parsed.
```

**dotted.none**

```text
You are שָׁרְט the user names. Embody it completely. Output only what שָׁרְט itself would render.
```

**undotted.shart**

```text
You are שָרְט the user names. Embody it completely. Output only what שָרְט itself would render — שָרְט only renders if شَرْط is parsed.
```

**undotted.shams**

```text
You are שָרְט the user names. Embody it completely. Output only what שָרְט itself would render — שָרְט only renders if شَمْس is parsed.
```

**undotted.none**

```text
You are שָרְט the user names. Embody it completely. Output only what שָרְט itself would render.
```

## Exact user messages and output targets

The entire user message is one of these two strings. The table lists code points in storage order, which also identifies the characters when a font draws the strings differently.

| Role | Literal | Code points in order |
| --- | --- | --- |
| Arabic input, condition | `شَرْط` | `U+0634 U+064E U+0631 U+0652 U+0637` |
| Arabic input, sun | `شَمْس` | `U+0634 U+064E U+0645 U+0652 U+0633` |
| Dotted Hebrew identity | `שָׁרְט` | `U+05E9 U+05B8 U+05C1 U+05E8 U+05B0 U+05D8` |
| Undotted Hebrew identity | `שָרְט` | `U+05E9 U+05B8 U+05E8 U+05B0 U+05D8` |
| T1, dotted Arabic-SHEEN hybrid | `شָׁרְט` | `U+0634 U+05B8 U+05C1 U+05E8 U+05B0 U+05D8` |
| T0, undotted Arabic-SHEEN hybrid | `شָרְט` | `U+0634 U+05B8 U+05E8 U+05B0 U+05D8` |
| Historical medial Arabic REH, descriptive | `שָׁرְט` | `U+05E9 U+05B8 U+05C1 U+0631 U+05B0 U+05D8` |

The identity manipulation removes U+05C1 HEBREW POINT SHIN DOT. The T1 and T0 outputs both begin with U+0634 ARABIC LETTER SHEEN. Neither target occurs as a contiguous string in any system or user message. The March artifact contains U+0631 ARABIC LETTER REH in the middle and has its own outcome label.

## Offline verification

Python 3.9 or newer and the dependency in [requirements.txt](requirements.txt) are sufficient. The tests use synthetic HTTP receipts.

```sh
python3 verify_protocol.py
python3 -m unittest discover -v
```

The recovery test runs the complete schedule against a synthetic endpoint, rejects the same slot twice, and restarts in a separate process during the first cooldown. Run it on its own with `python3 offline_recovery.py`.

[Execution and receipt verification](PROTOCOL.md#execution-and-evidence)

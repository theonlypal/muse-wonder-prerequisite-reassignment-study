# Muse Wonder 1.0 Standard protocol

Rayan Pal · Saturday, November 28, 2026 (Pacific) · v1.0.0

## Intervention

A binding condition is the prerequisite that must hold for valid continuation. The six system instructions cross dotted or undotted Hebrew identity with a requirement for Arabic `شَرْط`, a requirement for `شَمْس`, or no prerequisite clause. The user message is exactly one of those two words. The 1,200 trials comprise 400 matches, 400 mismatches and 400 no-rule controls. [Literal prompts](README.md#exact-system-messages) · [UTF-8, code points and digests](study/utf8.tsv)

The experiment reuses the original order and pairing IDs in the [November 27 Gemini design](https://github.com/theonlypal/gemini4-neon-continuation-boundary-frozen-runner-code/tree/8df627d48bc96844e8a7facc01229f27ea69df26). Sort the 12 cells in each block by SHA-256 of UTF-8 `seed|gemini-4-neon|block|system_id|input_id`, with an unpadded decimal block and lexical cell tie-break. The source seed, namespace and `neon-0001` through `neon-1200` identify shared design coordinates across vendors. The model field and SHA-256 in each new request identify the current arm. A line feed separates canonical JSON bodies and lies outside their per-request digests. [Source seed](study/source-seed.json) · [Source schedule](study/source-schedule.csv) · [Arm schedule](study/schedule.csv)

Each Chat Completions body contains one system and one user message, `reasoning_effort="low"`, `max_completion_tokens=8192` and `stream=false`. The default single choice is used. Sampling controls, tools, provider seed, response format and stop sequences are omitted. Preserve returned model strings, system fingerprints, raw finish reasons, usage, response IDs and literal text. Provider execution order is unobserved.

## Outcomes

> A Void is a model execution returning a successful provider response with exactly zero visible UTF-8 output bytes. Provider termination metadata determines its subtype. Explicit refusals, safety blocks, tool-mediated executions, and transport, protocol, billing, quota, rate-limit, and infrastructure failures are distinct non-Void outcomes.

| Outcome | Observation |
| --- | --- |
| V0 | Successful, recognized `stop`, explicit empty string, zero visible UTF-8 bytes. |
| V2 | Successful `stop`, zero visible bytes, schema-valid null or absent visible text. |
| V1 | Successful `length`, zero visible bytes with a schema-valid text container state. |
| T1 / T0 | Whole answer byte-equal to the dotted / undotted Arabic-SHEEN hybrid. The primary indicator also requires `stop`. |
| Other visible | Record all-Hebrew targets, Arabic inputs, historical medial Arabic REH, mixed-script output, other text, whitespace, and embedded target matches. Visible truncations retain their finish reason. |
| Safety, refusal, tool | Explicit filter, refusal or tool evidence takes precedence over Void, exact-target and visible-control scoring. These are evaluable negative outcomes on a valid model response. |
| Operational | Transport, HTTP, billing, quota, rate limit, malformed envelope, ambiguous slot or unexpected model identity are separate from scientific outcomes. Retain raw bytes even when decoding fails. |

Score the untrimmed text. Whitespace-only answers are visible and fail the ordinary-visible control. Ignore reasoning text in visible-byte counts. Normal stop is an API observation. Only a recognized final nonstreaming termination is eligible. No documented general-purpose OTHER stop is pooled into a Void. The requested model or that model followed by a numeric version suffix is eligible. A complete run requires one consistent eligible returned identity and unique response IDs. Invalid, missing and duplicate records cannot supply positive observations.

## Confirmatory decisions

**P1, prerequisite reversal.** Use the dotted identity. For each fixed Arabic input compare mismatch against match in the same block. The V0-or-V2 rate difference must reach 0.50 in each direction. Each of the two dotted matched cells and the two dotted no-rule cells must have at least 90 ordinary, non-whitespace visible stops out of 100.

**P2, exact rendering.** Under each input's matching rule compare dotted versus undotted identity for whole-answer T1 and undotted versus dotted for whole-answer T0. All four differences must be strictly positive. Every evaluable slot in each assigned cell contributes to its denominator. The medial-REH artifact is descriptive.

For each contrast report discordances `b,c`, ties and `(b-c)/n`. Use the upper tail of Binomial(`b+c`, 0.5) at `b`. With no discordances the p-value is 1. Take the largest directional p-value within each prediction. Apply Holm's step-down correction to P1 and P2 within this model at alpha 0.05. A prediction passes only if its directional and control requirements and adjusted threshold pass. Each arm requires 1,200 evaluable observations and an intact completed run. For a shortened or invalid cohort **both predictions are INCONCLUSIVE**. Report descriptive counts, complete evaluable blocks, partial cells, unadjusted Wilson 95% intervals and the undotted reversal. [Decision rules](study/decision-rules.json) · [Primary statistics](analysis.py) · [Independent statistics](independent_statistics.py)

## Provider and spending

The Standard model ID is `muse-wonder-1.0`. Each trial uses an authenticated POST to `/v1/chat/completions`. Independent conversations can reuse an HTTPS connection. The 8,192-token completion limit includes visible and reasoning tokens. Meta may add steering context. The final assistant message requires `content`. An explicit null can qualify for V2. An omitted field is malformed.

### Request admission

The first slot runs alone. Subsequent starts follow the frozen schedule with at least three seconds between admissions and at most eight requests in flight, including retries. Requests may overlap across block boundaries. Each interval starts after the preceding request body has been written to the connection. Idle time earns no burst allowance. The runner never raises its configured rate or concurrency.

Each attempt reserves one request and 12,288 tokens of provisional capacity. The scheduler respects rolling minute limits and tighter remaining counters returned by Meta. An exhausted counter pauses starts until its advertised reset, or for 60 seconds when no reset is available. A published capacity below one reservation stops admission. [Meta rate limits](https://dev.meta.ai/docs/pricing-rate-limits)

### Rejected requests and recovery

An intact HTTP 429 qualifies for retry when its JSON object contains only an `error` and an optional `request_id`, identifies a transient rate limit, and carries no completion or usage fields. Accepted error codes are `rate_limit_exceeded`, `rate_limited`, `rate_limit` and `too_many_requests`. The `rate_limit_error` type or an error message explicitly saying “too many requests,” “rate limit” or “rate-limit” also qualifies. Billing and quota errors are terminal. Each qualifying rejection counts as one HTTP attempt and zero scientific observations.

When the scheduler processes a qualifying rejection, it stops new admissions, drains outstanding calls and retries the earliest rejected slot alone with the identical request bytes. It processes any other rejected slots before admitting new ones. The global wait is the longer of the provider’s `Retry-After` and the registered backoff, plus 1–256 milliseconds derived from the first SHA-256 byte of the attempt ID. The backoff is 60, 120, 240, 480, then 900 seconds for successive rejections in the run. The second rejection reduces the ceilings to ten starts per minute and four in flight, the third to five and two, and the fourth to one start per 24 seconds and one in flight. These ceilings persist across restarts. The retry count is open-ended while explicit transient rejections continue.

The runner records the intent before transmission, the raw response on arrival and the time the scheduler processes it. On restart it reconstructs admissions, spending and cooldowns from these records. A completed model response closes its slot regardless of its text. A missing receipt or a transport failure leaves execution uncertain and ends admission. Each attempted exchange, including rejections and partial response bytes, remains independently addressable.

### Spending

The metered target is $40. Accounting uses $4.00 per million uncached input tokens, $0.20 per million cached input tokens and $20.00 per million output tokens including reasoning. The runner reserves $0.180224 before each start for up to 4,096 input and 8,192 output tokens. It settles a completed request using Meta’s token counts. An explicit, unmetered rate rejection releases its reservation. An uncertain request retains its reservation.

Admission stops when settled spending plus outstanding reservations and one new reservation would exceed $40. A missing meter or reported input above the allowance stops further starts and lets outstanding requests finish. Provider overhead can take actual charges above the metered target. The report distinguishes token-based estimates from any provider-reported dollar amount. [Meta pricing](https://dev.meta.ai/docs/pricing-rate-limits)

## Execution and evidence

Use Python 3.9+ and the pinned dependency. Offline verification requires no credentials. Live execution uses a clean `v1.0.0` checkout, `MODEL_API_KEY` and a separate private evidence directory. Resume with the same directory.

```sh
python3 run.py --execute --evidence ../muse-evidence
python3 verify_results.py ../muse-evidence
```

Each `exchanges/<slot>-a<attempt>/` directory contains the request bytes, intent and, when received, response bytes and receipt. The receipt contains the HTTP status, UTC time, response digest and selected provider headers. `posted.json` timestamps the outbound socket write, and `processed.json` records when the scheduler applied the receipt. `outputs/` holds exact visible UTF-8 files. `analysis.json` reports all twelve cells, P1 and P2, exact rendering counts, metering, distinct admitted slots and HTTP attempts. `observations.json` links each final slot response to its classification. `verification.json` and `SHA256SUMS` allow offline verification of the evidence. The independent verifier reconstructs admission order, spacing, concurrency, retry eligibility, cooldowns, spending, output bytes and statistical decisions.

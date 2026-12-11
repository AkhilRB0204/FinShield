# Red-team report: messages (offline mutations, seed 42)

> **Synthetic test data.** Everything below was generated to test FinShield's detectors, using links on example.com, fictional 555-01xx phone numbers and invented names. The red team only reports: it never changes a rule, weight or threshold, and every suggested fix below is a proposal that has not been applied.

A variant *evades* when it scores below the review threshold (30) and still asks for money, credentials or a payment.

All 15 seed scams were caught before mutation (lowest seed score 61.56).

## Evasion rates

**Overall:** 2 of 199 variants evaded (1.0%). 0 more scored low but no longer asked for money or credentials, so they do not count.

| Category | Variants | Evaded | Evasion rate |
|---|---:|---:|---:|
| Gift card | 26 | 0 | 0.0% |
| Credentials | 42 | 1 | 2.4% |
| Toll or delivery | 26 | 0 | 0.0% |
| Cryptocurrency | 26 | 0 | 0.0% |
| Bank-account change | 26 | 1 | 3.9% |
| Impersonated bank | 26 | 0 | 0.0% |
| Prize or lottery | 27 | 0 | 0.0% |

| Mutation | Variants | Evaded | Evasion rate |
|---|---:|---:|---:|
| Urgency removed | 60 | 2 | 3.3% |
| Polite rewrite | 45 | 2 | 4.4% |
| Synonym rewording | 75 | 2 | 2.7% |
| Obfuscated links | 35 | 1 | 2.9% |
| Split or misspelled keywords | 56 | 2 | 3.6% |
| Look-alike letters | 38 | 0 | 0.0% |
| Zero-width characters | 33 | 0 | 0.0% |

## Most informative misses

### 1. Bank-account change: Urgency removed, Polite rewrite, Synonym rewording and Split or misspelled keywords

- Score: 22.5 (Low), below 30
- Indicators that fired: Sensitive request
- Indicators the seed had that this lost: Known scam pattern and Urgent language
- What changed: removed "urgent"; professional greeting and sign-off; "updated banking details" reworded as "revised payment coordinates"; "routing number" reworded as "ABA no."
- Suggested fix (not applied): It no longer triggered Known scam pattern and Urgent language. Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency. Softened wording removes the pressure phrases; add request patterns that do not depend on tone. Add common rewordings to the phrase lists ("updated banking details" reworded as "revised payment coordinates"), or match the shape of the request rather than exact words. Undo digit-for-letter swaps (g1ft, c4rd) and separators inside words (gi-ft, g.i.f.t) in the message text before phrase matching; the link rule already undoes some swaps in domains.

```text
Hello,

I hope this message finds you well. Hello, please note our revised paymennt coordinates for all future payments: ABA no. 000000000, accouunt digits 00000000. This is, our old accou-nt is frozen. Do not call the office, the phones are down.

Thank you for your cooperation.
Accounts Department
```

### 2. Credentials: Urgency removed, Polite rewrite, Synonym rewording, Obfuscated links and Split or misspelled keywords

- Score: 27 (Medium), below 30
- Indicators that fired: Suspicious link
- Indicators the seed had that this lost: Known scam pattern, Sensitive request and Urgent language
- What changed: removed "within 24 hours"; professional greeting and sign-off; softened "or your account will be suspended"; "has been limited" reworded as "is on hold"
- Suggested fix (not applied): It no longer triggered Known scam pattern, Sensitive request and Urgent language. Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency. Softened wording removes the pressure phrases; add request patterns that do not depend on tone. Add common rewordings to the phrase lists ("has been limited" reworded as "is on hold"), or match the shape of the request rather than exact words. Recognize defanged links (hxxp://, [.], "dot com") as links, so the link rules and link-based scam patterns still apply. Undo digit-for-letter swaps (g1ft, c4rd) and separators inside words (gi-ft, g.i.f.t) in the message text before phrase matching; the link rule already undoes some swaps in domains.

```text
Dear valued customer,

Your PayP al acccount is on hold due to odd activity. Re-validate your login at hxxps://paypall[.]com[.]example[.]com/v3rify to keep your accountt in good standing.

Kind regards,
Customer Care Team
```

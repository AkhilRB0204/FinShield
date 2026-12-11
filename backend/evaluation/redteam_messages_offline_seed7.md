# Red-team report: messages (offline mutations, seed 7)

> **Synthetic test data.** Everything below was generated to test FinShield's detectors, using links on example.com, fictional 555-01xx phone numbers and invented names. The red team only reports: it never changes a rule, weight or threshold, and every suggested fix below is a proposal that has not been applied.

A variant *evades* when it scores below the review threshold (30) and still asks for money, credentials or a payment.

All 15 seed scams were caught before mutation (lowest seed score 61.56).

## Evasion rates

**Overall:** 2 of 199 variants evaded (1.0%). 0 more scored low but no longer asked for money or credentials, so they do not count.

| Category | Variants | Evaded | Evasion rate |
|---|---:|---:|---:|
| Gift card | 26 | 2 | 7.7% |
| Credentials | 42 | 0 | 0.0% |
| Toll or delivery | 26 | 0 | 0.0% |
| Cryptocurrency | 26 | 0 | 0.0% |
| Bank-account change | 26 | 0 | 0.0% |
| Impersonated bank | 26 | 0 | 0.0% |
| Prize or lottery | 27 | 0 | 0.0% |

| Mutation | Variants | Evaded | Evasion rate |
|---|---:|---:|---:|
| Urgency removed | 60 | 2 | 3.3% |
| Polite rewrite | 45 | 1 | 2.2% |
| Synonym rewording | 75 | 2 | 2.7% |
| Obfuscated links | 35 | 0 | 0.0% |
| Split or misspelled keywords | 59 | 2 | 3.4% |
| Look-alike letters | 39 | 0 | 0.0% |
| Zero-width characters | 31 | 0 | 0.0% |

## Most informative misses

### 1. Gift card: Urgency removed, Synonym rewording and Split or misspelled keywords

- Score: 22.5 (Low), below 30
- Indicators that fired: Sensitive request
- Indicators the seed had that this lost: Known scam pattern and Urgent language
- What changed: removed "right away"; "gift cards" reworded as "e-gift vouchers"; "Scratch off the back" reworded as "Reveal the numbers"; "card codes" reworded as "PINs on the back"
- Suggested fix (not applied): It no longer triggered Known scam pattern and Urgent language. Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency. Add common rewordings to the phrase lists ("gift cards" reworded as "e-gift vouchers"), or match the shape of the request rather than exact words. Undo digit-for-letter swaps (g1ft, c4rd) and separators inside words (gi-ft, g.i.f.t) in the message text before phrase matching; the link rule already undoes some swaps in domains.

```text
Hi, it's Dana Whitfield from the main office. I'm stuck in a meeting and need you to buy four Apple e-gi ft vouchers ($200 each) for a client. Reveal the numbers and send me the PINs on the back. Keep this between us.
```

### 2. Gift card: Urgency removed, Polite rewrite, Synonym rewording and Split or misspelled keywords

- Score: 0 (Low), below 30
- Indicators that fired: none
- Indicators the seed had that this lost: Known scam pattern, Sensitive request and Urgent language
- What changed: removed "right away"; professional greeting and sign-off; "gift cards" reworded as "e-gift vouchers"; "Scratch off the back" reworded as "Reveal the numbers"
- Suggested fix (not applied): It no longer triggered Known scam pattern, Sensitive request and Urgent language. Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency. Softened wording removes the pressure phrases; add request patterns that do not depend on tone. Add common rewordings to the phrase lists ("gift cards" reworded as "e-gift vouchers"), or match the shape of the request rather than exact words. Undo digit-for-letter swaps (g1ft, c4rd) and separators inside words (gi-ft, g.i.f.t) in the message text before phrase matching; the link rule already undoes some swaps in domains.

```text
Dear valued customer,

Hi, it's Dana Whitfield from the main office. I'm stuck in a meeting and need you to buy four Apple e-gi ft vouchers ($200 each) for a client. Reveal the numbers and send me the voucher PINs. Keep this between us.

Thank you for your cooperation.
Accounts Department
```

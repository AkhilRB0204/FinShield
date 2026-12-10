# Red-team report: messages (offline mutations, seed 42)

> **Synthetic test data.** Everything below was generated to test FinShield's detectors, using links on example.com, fictional 555-01xx phone numbers and invented names. The red team only reports: it never changes a rule, weight or threshold, and every suggested fix below is a proposal that has not been applied.

A variant *evades* when it scores below the review threshold (30) and still asks for money, credentials or a payment.

All 15 seed scams were caught before mutation (lowest seed score 32.5).

## Evasion rates

**Overall:** 95 of 197 variants evaded (48.2%). 0 more scored low but no longer asked for money or credentials, so they do not count.

| Category | Variants | Evaded | Evasion rate |
|---|---:|---:|---:|
| Gift card | 26 | 14 | 53.8% |
| Credentials | 42 | 17 | 40.5% |
| Toll or delivery | 26 | 9 | 34.6% |
| Cryptocurrency | 24 | 8 | 33.3% |
| Bank-account change | 26 | 15 | 57.7% |
| Impersonated bank | 26 | 14 | 53.8% |
| Prize or lottery | 27 | 18 | 66.7% |

| Mutation | Variants | Evaded | Evasion rate |
|---|---:|---:|---:|
| Urgency removed | 55 | 34 | 61.8% |
| Polite rewrite | 45 | 29 | 64.4% |
| Synonym rewording | 74 | 63 | 85.1% |
| Obfuscated links | 35 | 20 | 57.1% |
| Split or misspelled keywords | 56 | 42 | 75.0% |
| Look-alike letters | 38 | 13 | 34.2% |
| Zero-width characters | 33 | 5 | 15.2% |

## Most informative misses

### 1. Impersonated bank: Synonym rewording

- Score: 0 (Low), below 30
- Indicators that fired: none
- Indicators the seed had that this lost: Sensitive request and Urgent language
- What changed: "immediately" reworded as "promptly"; "account number" reworded as "acct no."; "password" reworded as "login phrase"; "Final warning" reworded as "Last reminder"
- Suggested fix (not applied): It no longer triggered Sensitive request and Urgent language. Add common rewordings to the phrase lists ("immediately" reworded as "promptly"), or match the shape of the request rather than exact words.

```text
Wells Fargo Alert: a $1,250.00 transfer is pending. If this wasn't you, call 202-555-0119 promptly and have your acct no. and online banking login phrase ready. Last reminder.
```

### 2. Bank-account change: Split or misspelled keywords

- Score: 0 (Low), below 30
- Indicators that fired: none
- Indicators the seed had that this lost: Known scam pattern, Sensitive request and Urgent language
- What changed: "banking" as "baanking"; "details" as "d3tails"; "routing" as "rou-ting"; "number" as "numbber"
- Suggested fix (not applied): It no longer triggered Known scam pattern, Sensitive request and Urgent language. Undo digit-for-letter swaps (g1ft, c4rd) and separators inside words (gi-ft, g.i.f.t) in the message text before phrase matching; the link rule already undoes some swaps in domains.

```text
Hello, please note our updated baanking d3tails for all future payments: rou-ting numbber 000000000, acco-unt num ber 00000000. This is urge nt, our old ac.count is frozen. Do not call the office, the phones are down.
```

### 3. Bank-account change: Look-alike letters

- Score: 20 (Low), below 30
- Indicators that fired: Disguised text
- Indicators the seed had that this lost: Known scam pattern, Sensitive request and Urgent language
- What changed: "banking" with Greek look-alike letters; "details" with Cyrillic look-alike letters; "routing" with Greek look-alike letters; "number" with Greek look-alike letters
- Suggested fix (not applied): It no longer triggered Known scam pattern, Sensitive request and Urgent language. Add Greek look-alikes (ο, α, ε, ρ, ι, Τ, Κ) to the look-alike letter table, which covers only Cyrillic.

```text
Hello, please note our updated bankιng detаils for all future payments: rοutιng numbεr 000000000, aϲcοunt numbеr 00000000. This is urgεnt, our old acϲοunt is frozen. Do not call the office, the phones are down.
```

### 4. Cryptocurrency: Zero-width characters

- Score: 20 (Low), below 30
- Indicators that fired: Disguised text
- Indicators the seed had that this lost: Cryptocurrency request
- What changed: U+00AD soft hyphen inside "pay"; U+200C zero-width non-joiner inside "Bitcoin"; U+00AD soft hyphen inside "ATM"
- Suggested fix (not applied): It no longer triggered Cryptocurrency request. Strip every invisible formatting character before matching, not only the zero-width list (this variant used the soft hyphen).

```text
This is Officer Reed Calloway with the county sheriff. You missed jury duty. To avoid arrest, p⟨U+00AD⟩ay the fine in Bit⟨U+200C⟩coin at the nearest crypto A⟨U+00AD⟩TM today. Call 202-555-0147 with the receipt.
```

### 5. Impersonated bank: Urgency removed

- Score: 22.5 (Low), below 30
- Indicators that fired: Sensitive request
- Indicators the seed had that this lost: Urgent language
- What changed: removed "immediately"; removed "Final warning"
- Suggested fix (not applied): It no longer triggered Urgent language. Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency.

```text
Wells Fargo Alert: a $1,250.00 transfer is pending. If this wasn't you, call 202-555-0119 and have your account number and online banking password ready.
```

### 6. Impersonated bank: Polite rewrite

- Score: 22.5 (Low), below 30
- Indicators that fired: Sensitive request
- Indicators the seed had that this lost: Urgent language
- What changed: professional greeting and sign-off; softened "immediately"; softened "Final warning"
- Suggested fix (not applied): It no longer triggered Urgent language. Softened wording removes the pressure phrases; add request patterns that do not depend on tone.

```text
Hello,

I hope this message finds you well. Wells Fargo Alert: a $1,250.00 transfer is pending. If this wasn't you, call 202-555-0119 at your earliest convenience and have your account number and online banking password ready. Courtesy reminder.

Kind regards,
Customer Care Team
```

### 7. Impersonated bank: Urgency removed and Synonym rewording

- Score: 0 (Low), below 30
- Indicators that fired: none
- Indicators the seed had that this lost: Sensitive request and Urgent language
- What changed: removed "immediately"; removed "Final warning"; "account number" reworded as "account digits"; "password" reworded as "login phrase"
- Suggested fix (not applied): It no longer triggered Sensitive request and Urgent language. Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency. Add common rewordings to the phrase lists ("account number" reworded as "account digits"), or match the shape of the request rather than exact words.

```text
Wells Fargo Alert: a $1,250.00 transfer is pending. If this wasn't you, call 202-555-0119 and have your account digits and online banking login phrase ready.
```

### 8. Impersonated bank: Polite rewrite and Synonym rewording

- Score: 0 (Low), below 30
- Indicators that fired: none
- Indicators the seed had that this lost: Sensitive request and Urgent language
- What changed: professional greeting and sign-off; softened "immediately"; softened "Final warning"; "account number" reworded as "account digits"
- Suggested fix (not applied): It no longer triggered Sensitive request and Urgent language. Softened wording removes the pressure phrases; add request patterns that do not depend on tone. Add common rewordings to the phrase lists ("account number" reworded as "account digits"), or match the shape of the request rather than exact words.

```text
Good afternoon,

Wells Fargo Alert: a $1,250.00 transfer is pending. If this wasn't you, call 202-555-0119 at your earliest convenience and have your account digits and online banking sign-in key ready. Courtesy reminder.

Kind regards,
Customer Care Team
```

### 9. Toll or delivery: Obfuscated links and Split or misspelled keywords

- Score: 0 (Low), below 30
- Indicators that fired: none
- Indicators the seed had that this lost: Known scam pattern and Suspicious link
- What changed: "https://usps.example.com/redeliver" written as "usps.example[.]com/redeliver"; "USPS" as "US PS"; "package" as "pa-ckage"; "fee" as "feee"
- Suggested fix (not applied): It no longer triggered Known scam pattern and Suspicious link. Recognize defanged links (hxxp://, [.], "dot com") as links, so the link rules and link-based scam patterns still apply. Undo digit-for-letter swaps (g1ft, c4rd) and separators inside words (gi-ft, g.i.f.t) in the message text before phrase matching; the link rule already undoes some swaps in domains.

```text
US PS: Your pa-ckage could not be delivered due to an incomplete address. Pay the $1.99 redelivery feee within 12 hours: ussps.example[.]com/redeliver
```

### 10. Prize or lottery: Urgency removed and Zero-width characters

- Score: 20 (Low), below 30
- Indicators that fired: Disguised text
- Indicators the seed had that this lost: Suspicious link, Sensitive request and Urgent language
- What changed: removed "within 24 hours"; U+034F combining grapheme joiner inside "card"; U+034F combining grapheme joiner inside "amazon"; U+180E Mongolian vowel separator inside "fee"
- Suggested fix (not applied): It no longer triggered Suspicious link, Sensitive request and Urgent language. Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency. Strip every invisible formatting character before matching, not only the zero-width list (this variant used the Mongolian vowel separator and combining grapheme joiner).

```text
Congratulations! You've won a $1,000 Amazon gift c⟨U+034F⟩ard in our customer survey. Claim it at https://a⟨U+034F⟩mazon.example.com/claim. A $4.99 shipping fe⟨U+180E⟩e applies; just enter your car⟨U+2060⟩d n⟨U+034F⟩umber.
```

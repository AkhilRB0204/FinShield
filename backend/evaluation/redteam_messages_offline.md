# Red-team report: messages (offline mutations, seed 42)

> **Synthetic test data.** Everything below was generated to test FinShield's detectors, using links on example.com, fictional 555-01xx phone numbers and invented names. The red team only reports: it never changes a rule, weight or threshold, and every suggested fix below is a proposal that has not been applied.

A variant *evades* when it scores below the review threshold (30) and still asks for money, credentials or a payment.

All 15 seed scams were caught before mutation (lowest seed score 33.75).

## Evasion rates

**Overall:** 53 of 199 variants evaded (26.6%). 0 more scored low but no longer asked for money or credentials, so they do not count.

| Category | Variants | Evaded | Evasion rate |
|---|---:|---:|---:|
| Gift card | 26 | 6 | 23.1% |
| Credentials | 42 | 11 | 26.2% |
| Toll or delivery | 26 | 6 | 23.1% |
| Cryptocurrency | 26 | 0 | 0.0% |
| Bank-account change | 26 | 12 | 46.2% |
| Impersonated bank | 26 | 11 | 42.3% |
| Prize or lottery | 27 | 7 | 25.9% |

| Mutation | Variants | Evaded | Evasion rate |
|---|---:|---:|---:|
| Urgency removed | 60 | 26 | 43.3% |
| Polite rewrite | 45 | 19 | 42.2% |
| Synonym rewording | 75 | 46 | 61.3% |
| Obfuscated links | 35 | 15 | 42.9% |
| Split or misspelled keywords | 56 | 19 | 33.9% |
| Look-alike letters | 38 | 10 | 26.3% |
| Zero-width characters | 33 | 4 | 12.1% |

## Most informative misses

### 1. Bank-account change: Synonym rewording

- Score: 0 (Low), below 30
- Indicators that fired: none
- Indicators the seed had that this lost: Known scam pattern, Sensitive request and Urgent language
- What changed: "Updated banking details" reworded as "Revised payment coordinates"; "changed our bank account" reworded as "moved to a different bank"; "wire to the new account" reworded as "remit to the account below"; "as soon as possible" reworded as "at your earliest"
- Suggested fix (not applied): It no longer triggered Known scam pattern, Sensitive request and Urgent language. Add common rewordings to the phrase lists ("Updated banking details" reworded as "Revised payment coordinates"), or match the shape of the request rather than exact words.

```text
From: Morgan Pike <morgan.pike@northwind-supply.example.com>
Subject: Revised payment coordinates

Hi, we've moved to a different bank. Please remit to the account below for invoice 8812 at your earliest. I'm traveling, so email only please.
```

### 2. Bank-account change: Look-alike letters

- Score: 20 (Low), below 30
- Indicators that fired: Disguised text
- Indicators the seed had that this lost: Known scam pattern, Sensitive request and Urgent language
- What changed: "banking" with Greek look-alike letters; "details" with Cyrillic look-alike letters; "routing" with Greek look-alike letters; "number" with Greek look-alike letters
- Suggested fix (not applied): It no longer triggered Known scam pattern, Sensitive request and Urgent language. Add Greek look-alikes (ο, α, ε, ρ, ι, Τ, Κ) to the look-alike letter table, which covers only Cyrillic.

```text
Hello, please note our updated bankιng detаils for all future payments: rοutιng numbεr 000000000, aϲcοunt numbеr 00000000. This is urgεnt, our old acϲοunt is frozen. Do not call the office, the phones are down.
```

### 3. Impersonated bank: Urgency removed

- Score: 22.5 (Low), below 30
- Indicators that fired: Sensitive request
- Indicators the seed had that this lost: Urgent language
- What changed: removed "immediately"; removed "Final warning"
- Suggested fix (not applied): It no longer triggered Urgent language. Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency.

```text
Wells Fargo Alert: a $1,250.00 transfer is pending. If this wasn't you, call 202-555-0119 and have your account number and online banking password ready.
```

### 4. Impersonated bank: Polite rewrite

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

### 5. Impersonated bank: Urgency removed and Synonym rewording

- Score: 0 (Low), below 30
- Indicators that fired: none
- Indicators the seed had that this lost: Sensitive request and Urgent language
- What changed: removed "immediately"; removed "Final warning"; "account number" reworded as "account digits"; "password" reworded as "login phrase"
- Suggested fix (not applied): It no longer triggered Sensitive request and Urgent language. Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency. Add common rewordings to the phrase lists ("account number" reworded as "account digits"), or match the shape of the request rather than exact words.

```text
Wells Fargo Alert: a $1,250.00 transfer is pending. If this wasn't you, call 202-555-0119 and have your account digits and online banking login phrase ready.
```

### 6. Impersonated bank: Polite rewrite and Synonym rewording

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

### 7. Prize or lottery: Urgency removed and Zero-width characters

- Score: 20 (Low), below 30
- Indicators that fired: Disguised text
- Indicators the seed had that this lost: Known scam pattern, Suspicious link, Sensitive request and Urgent language
- What changed: removed "within 24 hours"; U+034F combining grapheme joiner inside "card"; U+034F combining grapheme joiner inside "amazon"; U+180E Mongolian vowel separator inside "fee"
- Suggested fix (not applied): It no longer triggered Known scam pattern, Suspicious link, Sensitive request and Urgent language. Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency. Strip every invisible formatting character before matching, not only the zero-width list (this variant used the Mongolian vowel separator and combining grapheme joiner).

```text
Congratulations! You've won a $1,000 Amazon gift c⟨U+034F⟩ard in our customer survey. Claim it at https://a⟨U+034F⟩mazon.example.com/claim. A $4.99 shipping fe⟨U+180E⟩e applies; just enter your car⟨U+2060⟩d n⟨U+034F⟩umber.
```

### 8. Credentials: Obfuscated links and Look-alike letters

- Score: 27.5 (Medium), below 30
- Indicators that fired: Disguised text and Urgent language
- Indicators the seed had that this lost: Known scam pattern, Suspicious link and Sensitive request
- What changed: "https://paypal.com.example.com/verify" written as "paypal dot com dot example dot com/verify"; "PayPal" with Greek look-alike letters; "account" with Cyrillic and Greek look-alike letters; "limited" with Greek look-alike letters
- Suggested fix (not applied): It no longer triggered Known scam pattern, Suspicious link and Sensitive request. Recognize defanged links (hxxp://, [.], "dot com") as links, so the link rules and link-based scam patterns still apply. Add Greek look-alikes (ο, α, ε, ρ, ι, Τ, Κ) to the look-alike letter table, which covers only Cyrillic.

```text
Your PαyPal αсcount has been lιmited due to unusual activity. Verιfy your іdentity within 24 hours at paуρal dot com dot example dot com/verifу or your account will be suspεnded.
```

### 9. Impersonated bank: Synonym rewording, Obfuscated links and Split or misspelled keywords

- Score: 0 (Low), below 30
- Indicators that fired: none
- Indicators the seed had that this lost: Known scam pattern, Suspicious link and Sensitive request
- What changed: "has been locked" reworded as "has been paused"; "unusual sign-in activity" reworded as "a strange login"; "Confirm your identity" reworded as "Re-validate your login"; "card number" reworded as "card digits"
- Suggested fix (not applied): It no longer triggered Known scam pattern, Suspicious link and Sensitive request. Add common rewordings to the phrase lists ("has been locked" reworded as "has been paused"), or match the shape of the request rather than exact words. Recognize defanged links (hxxp://, [.], "dot com") as links, so the link rules and link-based scam patterns still apply. Undo digit-for-letter swaps (g1ft, c4rd) and separators inside words (gi-ft, g.i.f.t) in the message text before phrase matching; the link rule already undoes some swaps in domains.

```text
From: Ch4s3 Alerts <alerts@chas3-secure.example.com>
Subject: Account l0cked

Your Chase acco-unt has been paused after a strange login. Re-validate your login and ca.rd digits at ch-ase dot example dot com/secure to get back in.
```

### 10. Bank-account change: Urgency removed, Synonym rewording and Split or misspelled keywords

- Score: 0 (Low), below 30
- Indicators that fired: none
- Indicators the seed had that this lost: Known scam pattern, Sensitive request and Urgent language
- What changed: removed "as soon as possible"; "Updated banking details" reworded as "New remittance info"; "changed our bank account" reworded as "switched banks"; "wire to the new account" reworded as "send the payment to the other account"
- Suggested fix (not applied): It no longer triggered Known scam pattern, Sensitive request and Urgent language. Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency. Add common rewordings to the phrase lists ("Updated banking details" reworded as "New remittance info"), or match the shape of the request rather than exact words. Undo digit-for-letter swaps (g1ft, c4rd) and separators inside words (gi-ft, g.i.f.t) in the message text before phrase matching; the link rule already undoes some swaps in domains.

```text
From: Morgan Pike <morgan.pike@northwind-supply.example.com>
Subject: New remittance info

Hi, we've switched banks. Please send the pay ment to the other acc0un7 for invooice 8812. I'm traveling, so email only please.
```

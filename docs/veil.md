# veil: AI on loan data without real customer data reaching the model

veil sits between an application and an LLM. Two modes:

| Mode | What reaches the LLM | Status |
|---|---|---|
| **Text** (letters, complaints, call notes, questions) | the text with personal data replaced by placeholders (`PERSON_1`, `SSN_1`); real values are put back into the answer for authorised callers | detection built |
| **Code, not data** (questions about the database) | table schemas and safe synthetic sample rows from [loansynth](loansynth.md); the LLM writes SQL, the SQL runs inside on real data, only aggregates come back (small groups hidden) | planned |

All values in this repo are synthetic.

## Step 1: detection with patterns + checksums

`privacy/veil/detect.py`: plain Python, no libraries.

| Entity | Pattern | Validity check (removes look-alikes) |
|---|---|---|
| SSN | `123-45-6789`, `123 45 6789`, or 9 digits right after "SSN"/"social" | never-issued ranges: area 000, 666, 9xx; group 00; serial 0000 |
| Credit card | 13–19 digits, spaces/dashes allowed | Luhn checksum |
| Routing number | 9 digits right after "routing"/"ABA" | ABA 3-7-1 checksum |
| Bank account | 6–17 digits right after "account"/"acct" | context word directly before the number |
| Phone | US formats; 10 plain digits only right after "phone"/"call"/"tel" | area and exchange codes start with 2–9 |
| Email | `name@domain.tld` | |
| Loan number | `LN-00001234` (the lender's own ID format) | |

When two finds overlap, the stronger evidence wins (a checksum-validated routing number beats
"digits after the word account").

## Step 2: labelled test set (lean)

`privacy/veil/testset.py`: 300 seeded documents from 11 templates (letters, call notes,
complaints, autopay and wire instructions, notices). Every planted value is recorded with its
exact position. Each document also carries look-alikes that must **not** be flagged (amounts,
dates, ZIP codes, 10-digit references, a 16-digit number that fails the Luhn check) and hard
formats (SSN and phone without separators).

```bash
make veil-eval
```

| Entity | Planted | First run: recall | First run: false alarms | Now: recall | Now: false alarms |
|---|---|---|---|---|---|
| SSN | 82 | 67.1 % | 0 | **100 %** | 0 |
| Credit card | 55 | 100 % | 0 | 100 % | 0 |
| Routing number | 54 | 100 % | 0 | 100 % | 0 |
| Bank account | 54 | 100 % | **27** | 100 % | **0** |
| Phone | 164 | 83.5 % | 0 | **100 %** | 0 |
| Email | 110 | 100 % | 0 | 100 % | 0 |
| Loan number | 165 | 100 % | 0 | 100 % | 0 |
| **All structured** | **684** | **92.1 %** | **27** | **100 %** | **0** |
| Person name | 246 | 0 % | | 0 % | |
| Street address | 27 | 0 % | | 0 % | |

What the first run caught:
- **Missed:** every SSN and phone written without separators (`123456789`, `2145550147`).
  Fix: accept plain digits only when a context word ("SSN", "phone") is directly in front.
- **False alarms:** in "acct 12345678, reference 9876543210" the reference was flagged too,
  because "acct" was within 40 characters. Fix: the context word must come *directly* before
  the number.

**Caveat:** the fixes were tuned on this same test set, so 100 % is optimistic. A test set
with phrasing written independently of the detector is next-level work.

**Names and addresses: 0 %.** Patterns can't tell "Bill Hope" is a person; that needs a
language model (next step: Presidio + spaCy).

# loansynth: fake loan data that behaves like the real data

loansynth learns the patterns of a confidential table and generates new, fake rows that
nobody owns. A fake table is only worth sharing if it passes four separate checks:

| Check | Question | Target |
|---|---|---|
| Fidelity | Do the fake columns and their relationships match the real ones? | ≥ 85 % (SDMetrics) |
| Rules | Any impossible rows (balance above the loan amount, rate above 100 %)? | 0 |
| Usefulness | A model trained on fake rows, tested on real ones: almost as good as one trained on real rows? | AUC gap ≤ 0.03 |
| Privacy | Can an attacker tell whether a person was in the real data? | ≈ random guessing |

Decision record: [ADR 0009](adr/0009-loansynth-training-data-and-sdv.md).

## Training data

```bash
make up s=postgres
make training-data loans=10000 days=120   # separate database; the main one is untouched
make loansynth-baseline
```

`lendstack_training` holds 10,632 loans, simulated for 120 business days. loansynth reads
**one row per loan**: product, amount, rate, term, monthly payment, balance, status, months on
book, the borrower's credit score, income and state, and whether the loan was ever 30+ days
late. No IDs, names, SSNs, emails or addresses.

It splits the rows into 80 % to **train** the generator and 20 % **held back**. The held-back
rows are never shown to the generator; later steps test usefulness and privacy against them.

## Step 1: the baseline (Gaussian copula)

A **Gaussian copula** is a statistical model, not a neural network:

1. It learns each column's distribution on its own.
2. It turns each column into a bell-curve-shaped version and learns the correlation between
   every pair of columns.
3. To generate, it samples correlated bell-curve values and maps each one back to its column's
   real shape.

It is fast and needs little data, so it is the standard first baseline.

### Results (8,506 training rows → 8,506 fake rows, 5 s, 414 MB RAM)

| Fidelity vs the training rows | Overall | Column shapes | Column-pair trends |
|---|---|---|---|
| **Fake rows (Gaussian copula)** | **83.1 %** | 94.5 % | 71.8 % |
| Real held-back rows (the ceiling) | 97.1 % | 98.1 % | 96.1 % |

| Rule (from the source database's CHECK constraints) | Real rows breaking it | Fake rows breaking it |
|---|---|---|
| Balance cannot exceed the loan amount | 0 | **2,840 (33 %)** |
| Paid-off loans owe nothing | 0 | **618** |
| The other 5 rules (positive amounts, rate 0–1, credit score 300–850…) | 0 | 0 |

Same input, same fake rows: two runs produce byte-identical files.

### What the numbers say

- **Columns one at a time look right (94.5 %), but their relationships don't (71.8 %).** The
  weakest pairs all involve product and term: product ↔ term 52 %, product ↔ rate 56 %,
  term ↔ rate 56 %. A real 30-year mortgage has a large amount, a low rate and a 360-month
  term; the copula mixes these up because it squeezes categories onto a number line and
  learns only straight-line correlations.
- **The held-back real rows score 97.1 %**, not 100 %, because two random samples of real data
  differ a little. That is the practical ceiling to compare against.
- **A third of the fake rows are impossible.** Balance and loan amount are sampled with a
  correlation but no rule saying one must stay below the other. The model knows nothing about
  business rules unless you tell it (step 3).
- **Simple shares survive:** the share of loans ever 30+ days late is 3.40 % real vs 3.44 %
  fake, and paid-off loans 7.5 % vs 7.3 %.

Below the 85 % target on purpose: this is the baseline the next generators and the rule
constraints must beat.

## Step 2: neural-network generators (CTGAN, TVAE)

```bash
make loansynth-compare            # all three generators, CPU, ~4 minutes
```

| Generator | How it learns |
|---|---|
| Gaussian copula | Statistics: each column's distribution + linear correlations (step 1) |
| **CTGAN** | A GAN: one network generates rows, a second network (the critic) tries to tell them from real rows; both improve until the critic can't |
| **TVAE** | A variational autoencoder: a network compresses each row to a few numbers and learns to rebuild it; new rows are rebuilt from random numbers |

Same 8,506 training rows, same scoring, 300 training passes (epochs), each generator in its own
fresh process so its memory is measured alone. CPU only: PyTorch's Mac GPU backend needs a
newer macOS than this laptop runs.

### Results

| Generator | Overall fidelity | Column shapes | Column-pair trends | Rule-breaking rows | Ever 30+ days late | Training time | Peak memory |
|---|---|---|---|---|---|---|---|
| Gaussian copula | 83.1 % | **94.5 %** | 71.8 % | 3,458 | **3.44 %** | **1 s** | 374 MB |
| CTGAN | 85.8 % | 91.0 % | 80.7 % | 3,608 | 14.64 % | 176 s | 484 MB |
| **TVAE** | **90.4 %** | 91.8 % | **89.0 %** | **3,182** | 6.51 % | 45 s | 437 MB |
| *Real held-back rows (ceiling)* | *97.1 %* | *98.1 %* | *96.1 %* | *0* | *3.40 %* | | |

Fixed seeds: running a generator twice gives the same scores.

### What the numbers say

- **TVAE is the best overall (90.4 %), above the 85 % target**, and it fixes most of what the
  copula got wrong: column-pair trends rise from 71.8 % to 89.0 %. It learns combinations such
  as "mortgage → 360 months, large amount, low rate" that a straight-line correlation can't
  express.
- **The overall score hides the rare column that matters most.** Only 3.40 % of real loans were
  ever 30+ days late. CTGAN produces 14.64 % (4× too many) and TVAE 6.51 % (2×), while the
  "worse" copula gets 3.44 %. A late-payment model trained on CTGAN's rows would learn the
  wrong base rate. This is why usefulness gets its own test (step 4) instead of trusting one
  fidelity number.
- **No generator learns the business rules.** All three produce about 3,200–3,600 rows where the
  balance exceeds the loan amount or a paid-off loan still owes money. Better networks learn
  patterns better, but a hard limit has to be stated explicitly (step 3).
- **All three fit the laptop:** under 0.5 GB of memory and under 3 minutes each.

## Step 3: business rules → 0 impossible rows

```bash
make loansynth-rules              # retrain all three with the rules, CPU, ~15 minutes (CTGAN is slowest)
```

**12 rules**, each true for all 10,632 real loans (found by profiling the real data first):
the 7 database CHECK constraints, plus *each product has exactly one term*, *payment = the
standard loan formula to the cent*, *rates come in 1/8 % steps*, *active loans owe something*,
and *no missing values*. Before step 3, **100 % of fake rows broke at least one rule** (the
payment never matched the formula).

Three layers, each catching what the previous one can't:

| Layer | How | Fixes |
|---|---|---|
| 1. Constraints in the model | SDV `FixedCombinations(product, term)` and `Inequality(balance ≤ principal)`: the model learns the gap "principal − balance", which can't go negative | product/term pairs, balance above the loan amount |
| 2. Compute, don't generate | the payment is dropped from training and recalculated by formula; rates rounded to the 1/8 % step; paid-off → balance 0 | payment, rate step, paid-off balance |
| 3. Reject and resample | drop any row still breaking a rule, sample replacements | the rest (active loans with balance 0) |

| Rule (rows breaking it, TVAE) | No rules | + layer 1 | + layer 2 | + layer 3 |
|---|---|---|---|---|
| balance cannot exceed principal | 2,684 | 0 | 0 | 0 |
| term matches the product | 169 | 0 | 0 | 0 |
| payment matches the loan formula | 8,506 | n/a | 0 | 0 |
| rate is in 1/8 % steps | 8,437 | 8,441 | 0 | 0 |
| paid-off loans owe nothing | 498 | 770 | 0 | 0 |
| active loans owe something | 51 | 123 | 123 | **0** (272 rows rejected) |

| Generator | Bad rows: before → after | Rows rejected | Fidelity: before → after | Ever 30+ days late (real 3.40 %) |
|---|---|---|---|---|
| Gaussian copula | 8,506 → **0** | 6 | 83.1 % → 81.9 % | 3.56 % |
| CTGAN | 8,506 → **0** | 496 | 85.8 % → 79.5 % | 1.59 % |
| **TVAE** | 8,506 → **0** | 272 | 90.4 % → **89.1 %** | **2.96 %** |

- Rules cost TVAE only 1.3 fidelity points, and its late-payment share moved much closer to
  the real one (6.51 % → 2.96 %). CTGAN lost the most (−6.3 points).
- Rejection is the safety net, not the plan: it replaced 3 % of TVAE's rows.

## Step 4: privacy check (lean): copies and near-copies

```bash
make loansynth-privacy
```

For every fake row, the distance to the most similar real row (numbers scaled 0–1, a different
category = 1). Two checks:

1. **Exact copies** of training rows: must be 0.
2. **Closer to training or held-back rows?** Compare each fake row's nearest training row with
   its nearest held-back row (equal-size samples). The generator never saw the held-back rows,
   so without memorising, ~50 % of fake rows land closer to the training side.

| Generator (rule-enforced tables) | Exact copies | Closer to training | Median distance to nearest training row | Result |
|---|---|---|---|---|
| Gaussian copula | 0 | 50.4 % | 0.299 | PASS |
| CTGAN | 0 | 50.8 % | 0.280 | PASS |
| **TVAE** | 0 | 50.6 % | 0.157 | PASS |
| *Real held-back rows* | | | *0.134* | |

- TVAE's rows are the most realistic (median distance closest to real unseen rows) without
  sitting closer to the training rows than to unseen ones.
- Before the rules, TVAE scored 55.6 % "closer to training" (a mild memorising signal); after
  retraining with rules it is 50.6 %. The likely reason is that the payment column is now
  computed instead of learned, but this was not isolated.
- **This is a sanity check, not a privacy proof.** Distance-based checks can pass while targeted
  attacks still succeed. Stronger tests (membership inference, Anonymeter, differential
  privacy) are next-level work.

## Chosen generator

**TVAE with the rules**: 89.1 % fidelity, 0 impossible rows, 0 copies, no memorising signal.
veil's "code, not data" mode uses its rows as the safe sample an AI sees instead of real loans.

## Next level (later)

- Utility test: a late-payment model trained on fake rows, tested on real rows (TSTR)
- Membership-inference attack, Anonymeter; differential privacy (MST/AIM)
- Multi-table (borrower → loan → payments) and payment histories over time

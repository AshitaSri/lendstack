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

## Next steps

1. **Business rules** as generator constraints, plus the post-check above → 0 violations.
2. **Usefulness:** train a late-payment model on fake rows, test it on real rows (TSTR).
3. **Privacy attacks:** membership inference, singling out, linkability.

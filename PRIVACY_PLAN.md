# Privacy Lab — Build Plan

Two tools, one goal: **use AI on sensitive loan data without real information ever reaching the AI.**

1. **`loansynth`** — a synthetic data maker. Learns the patterns of a (pretend-secret) loan database and produces fake data that behaves the same, with a report proving it is useful AND private.
2. **`veil`** — a privacy gateway. Sits between any app and any LLM. Profiles, tokenizes, redacts and scans everything going out, puts real values back on the way in, and logs every call.

**Test bed:** LendStack's simulator data is treated as the "real, secret" database. Only synthetic or public data is ever used. Nothing from any employer or client.

**Repo:** inside the `lendstack` repo under `privacy/loansynth/` and `privacy/veil/`, using LendStack's gold tables as input. Each tool still gets its own README section, results and demo, and can be split into its own repo later.

**When:** LendStack weeks 8–17 (after the lakehouse exists). "Week 1" below = LendStack week 8.

---

## What "as good as possible" means (the quality bar)

Most hobby projects stop at "it generates fake data" or "it masks names". This one is judged on **numbers**:

| Tool | Measure | Target |
|---|---|---|
| loansynth | Fidelity: column shapes + pairwise relationships match (SDMetrics quality score) | ≥ 85% |
| loansynth | Utility: delinquency model trained on fake, tested on real (TSTR) vs trained on real | AUC gap ≤ 0.03 |
| loansynth | Privacy: membership-inference attack success, singling-out / linkability / inference risk (Anonymeter) | Attack ≈ random guessing; risk reported with confidence intervals |
| loansynth | Business rules: balance ≥ 0, payments after origination, payoff ends a loan | 0 violations |
| veil | PII recall per entity on a labeled test set (SSN, name, account, address, phone, email, DOB) | ≥ 99% for structured IDs, ≥ 95% for names |
| veil | End-to-end leak rate (real PII reaching the LLM) | Reported honestly, driven toward 0 |
| veil | Task quality with vs without gateway (extraction / summarization accuracy) | Drop ≤ 3 points |
| veil | Latency added per call | < 150 ms for text under 2k tokens |

---

## Tool 1: loansynth (synthetic data maker)

### How it works
```
real tables ──► profile ──► preprocess (types, constraints) ──► train generator ──► sample
                                                                                     │
                     evaluation report ◄── fidelity · utility · privacy · rules ◄───┘
```

### Build steps
- [ ] **S1. Single table, baseline.** `loans` table → SDV GaussianCopula → sample → SDMetrics quality report. Learn what "fidelity" means.
- [ ] **S2. Better generators.** Add CTGAN and TVAE; compare all three in one table (quality, training time, memory on 8 GB Mac).
- [ ] **S3. Business rules.** Encode constraints (balance ≥ 0, dates in order, status transitions) as SDV constraints + a post-check; count violations.
- [ ] **S4. Utility test (TSTR).** Train the same delinquency model on real vs fake, test both on held-out real data; report AUC gap.
- [ ] **S5. Privacy tests.** Anonymeter (singling out, linkability, inference); a membership-inference attack; DCR shown only as a sanity check (see "DCR Delusion" paper for why it's not enough).
- [ ] **S6. Differential privacy.** Add a DP generator (AIM or MST via private-pgm / smartnoise-synth). Plot the privacy–utility trade-off across ε = 0.5, 1, 3, 10.
- [ ] **S7. Multi-table.** borrowers → loans → payments with keys preserved (SDV HMA); check that joins and per-borrower counts look real.
- [ ] **S8. Time series.** Payment histories as sequences (SDV PAR or a custom approach); check that late-payment streaks look real.
- [ ] **S9. Product shape.** CLI (`loansynth fit/sample/report`), a config file, an HTML evaluation report, and a FastAPI endpoint.
- [ ] **S10 (stretch).** A diffusion model (TabDDPM) comparison; generate free-text letters with planted PII for veil's test set.

---

## Tool 2: veil (privacy gateway)

### How it works
```
app ──► veil ──────────────────────────────────────────────► LLM
         │ 1. detect PII (regex+checksum, Presidio, small local model)
         │ 2. apply policy: tokenize / surrogate / generalize / block
         │ 3. outgoing scanner (last check) + audit log
         │                                                     │
app ◄── veil ◄─────────────────────────────────────────────────┘
         4. scan response (AI may invent or echo PII)
         5. put real values back (only for allowed users)
```

### Build steps
- [ ] **V1. Detection v1.** Regex + checksums (SSN format rules, Luhn for cards, routing numbers), phone, email. Unit tests.
- [ ] **V2. Labeled test set.** 300+ synthetic loan letters/complaints/call notes with planted PII at known positions (from loansynth S10 or a script), including tricky cases: "SSN is one two three…", spaced digits, typos, names that are also words ("Bill", "Hope").
- [ ] **V3. Detection v2.** Add Presidio NER + custom recognizers (loan numbers, account formats). Measure precision/recall per entity.
- [ ] **V4. Detection v3.** Add a small local model (e.g. a GLiNER-style NER or small open LLM) as a third detector; ensemble the three; measure the gain.
- [ ] **V5. Transform.** Consistent placeholders per session (`PERSON_1` stays the same person), keyed-hash tokens for IDs, realistic surrogates (fake but realistic names keep the AI's quality higher), generalization for dates/amounts.
- [ ] **V6. Rehydration.** Map placeholders in the AI's answer back to real values, only for authorised callers. Handle the AI rewording or splitting placeholders.
- [ ] **V7. Policy engine.** YAML per client: which entities, which action, which LLM destinations are allowed, block vs mask. Default = block when unsure.
- [ ] **V8. Proxy.** An OpenAI-compatible HTTP proxy (FastAPI) so any app just changes its base URL; plus a Python SDK; plus an MCP server for agents.
- [ ] **V9. Audit + scanner.** Every call logged: entity counts, policy decision, hash of the prompt (not the prompt). Final outgoing scanner that blocks anything left. Response scanning.
- [ ] **V10. Structured mode ("code, not data").** Tools that expose only schema + profiles to an agent; agent writes SQL; SQL runs inside on real data; results return as aggregates with small groups (< 10) suppressed.
- [ ] **V11. Evaluation.** Leak rate end-to-end; task quality with vs without veil (extraction accuracy on LendStack letters); latency; adversarial set (obfuscation, prompt injection asking the AI to reveal placeholders, attribute inference from context).
- [ ] **V12. Product shape.** Docker image, docs, demo video: a hardship letter goes in, the LLM only ever sees placeholders, the user sees the real answer, the audit log shows zero leaks.

---

## Reading list (read alongside the build, not before)

Read the **must-reads** fully; skim the rest for the idea and the evaluation method. After each, write 5 lines in `docs/reading-notes.md`: the idea, the method, the key number, what it changes in our build.

### Foundations (week 1–2)
- **Must** — Sweeney, *k-Anonymity: A Model for Protecting Privacy* (2002). Why removing names isn't enough; quasi-identifiers.
- **Must** — Narayanan & Shmatikov, *Robust De-anonymization of Large Sparse Datasets* (Netflix prize, 2008) — https://arxiv.org/abs/cs/0610105
- **Must (ch. 1–3)** — Dwork & Roth, *The Algorithmic Foundations of Differential Privacy* — https://www.cis.upenn.edu/~aaroth/Papers/privacybook.pdf

### Synthetic data (with loansynth)
- **Must** — Xu et al., *Modeling Tabular Data using Conditional GAN* (CTGAN) — https://arxiv.org/abs/1907.00503
- **Must** — Stadler, Oprisanu, Troncoso, *Synthetic Data – Anonymisation Groundhog Day* — https://arxiv.org/abs/2011.07018 (why synthetic data isn't automatically private)
- **Must** — Giomi et al., *A Unified Framework for Quantifying Privacy Risk in Synthetic Data* (Anonymeter) — https://arxiv.org/abs/2211.10459
- **Must** — Yao et al., *The DCR Delusion: Measuring the Privacy Risk of Synthetic Data* — https://arxiv.org/abs/2505.01524
- McKenna et al., *Winning the NIST Contest* (MST) — https://arxiv.org/abs/2108.04978
- McKenna et al., *AIM: An Adaptive and Iterative Mechanism for DP Synthetic Data* — https://arxiv.org/abs/2201.12677
- Kotelnikov et al., *TabDDPM: Modelling Tabular Data with Diffusion Models* — https://arxiv.org/abs/2209.15421
- Qian et al., *Synthcity: a benchmark framework for synthetic data* — https://arxiv.org/abs/2301.07573
- UK FCA Synthetic Data Expert Group report — https://www.fca.org.uk/publication/corporate/report-using-synthetic-data-in-financial-services.pdf

### Attacks (know what you defend against)
- **Must** — Shokri et al., *Membership Inference Attacks Against ML Models* — https://arxiv.org/abs/1610.05820
- Carlini et al., *Extracting Training Data from Large Language Models* — https://arxiv.org/abs/2012.07805
- **Must** — Staab et al., *Beyond Memorization: Violating Privacy via Inference with LLMs* — https://arxiv.org/abs/2310.07298 (LLMs guess location/age from harmless text; why redaction alone fails)

### Text anonymization (with veil)
- **Must** — Krčo et al., *RAT-Bench: A Comprehensive Benchmark for Text Anonymization* — https://arxiv.org/abs/2602.12806
- *Benchmarking Advanced Text Anonymisation Methods* (Presidio numbers) — https://arxiv.org/abs/2404.14465
- *PRvL: LLMs for PII Redaction* — https://arxiv.org/abs/2508.05545
- *SurrogateShield: Beyond Redaction for LLM Interactions* — https://arxiv.org/abs/2606.29567

### Tools and docs (reference while coding)
SDV + SDMetrics · Anonymeter (github.com/statice/anonymeter) · private-pgm / smartnoise-synth · OpenDP · Microsoft Presidio · GLiNER · synthcity

---

## Schedule (~8–10 hrs/week)

Runs after LendStack Week 4 (needs the simulator's data). About 10 weeks.

| Week | loansynth | veil | Reading |
|---|---|---|---|
| 1 | S1 baseline | V1 regex + checksums | Sweeney, Netflix |
| 2 | S2 generators, S3 rules | — | Dwork & Roth ch. 1–3 |
| 3 | S4 utility (TSTR) | V2 labeled test set | CTGAN |
| 4 | S5 privacy tests | — | Groundhog Day, Anonymeter, DCR Delusion |
| 5 | S6 differential privacy | — | MST, AIM |
| 6 | S7 multi-table, S8 time series | V3 Presidio | Shokri |
| 7 | — | V4 ensemble, V5 transform, V6 rehydrate | RAT-Bench, Staab |
| 8 | — | V7 policy, V8 proxy, V9 audit | PRvL, SurrogateShield |
| 9 | S9 product shape | V10 code-not-data, V11 evaluation | — |
| 10 | Write-up + demo | V12 product shape + demo | — |

Each tool ends with: README results table (the quality bar above), a 2–3 min demo video, and a LinkedIn post about one surprising finding (e.g. "my synthetic data passed the simple check but failed a real attack").

---

## Progress log
- 2026-11-29: Plan created.

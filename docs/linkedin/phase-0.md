# LinkedIn draft — Phase 0 (foundation)

_Status: draft. Edit in your own voice before posting. Structure: problem → what I built → one
number → one lesson._

---

I'm building a full lending data platform + AI layer on an 8 GB MacBook Air. Week 1 was the
boring part that decides whether everything after it works.

**The problem:** I want to show how a lender could use AI on sensitive loan data without real
customer information ever reaching an LLM. Before any AI, I need a data platform. Before a data
platform, I need a foundation that runs on a laptop and checks itself.

**What I built (week 1):**
• One command (`make up`) starts Postgres, S3-compatible storage and Airflow, and waits until all
  three are healthy
• Every container has a memory cap, and a test fails if they add up to more than my laptop can give
• Secrets are generated at random on first run and can never be committed (a test checks this too)
• CI on every push: exact dependency versions from a lock file, lint, 40 tests

**One number:** the whole stack idles at ~1.2 GB of RAM and is healthy in ~23 seconds.

**One lesson:** pin versions and let CI be loud. The official MinIO image I planned to use had
disappeared from Docker Hub, so I switched to RustFS and wrote down why. Then my first CI run
failed in under a minute because I'd referenced an action tag that doesn't exist. Annoying, but
that is the point: a red ❌ on day one beats a silent surprise in week ten.

Next: a simulator that runs a fake lending company, one business day at a time, messy data
included.

All data in this project is synthetic or public.

#DataEngineering #Airflow #Docker #CICD #PortfolioProject

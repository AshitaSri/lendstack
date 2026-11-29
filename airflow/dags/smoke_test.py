"""Smoke-test DAG: proves the scheduler can run a task end to end. Touches no data."""

from datetime import datetime

from airflow.sdk import dag, task


@dag(
    schedule=None,  # only runs when triggered by hand
    start_date=datetime(2026, 1, 1),
    catchup=False,
    tags=["smoke"],
)
def smoke_test():
    @task
    def say_hello() -> str:
        return "LendStack Airflow is alive"

    say_hello()


smoke_test()

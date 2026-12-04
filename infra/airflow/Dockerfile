# Airflow image for LendStack = the official Airflow image + a SEPARATE Python environment
# (/opt/lendstack/.venv) with LendStack's own libraries, installed exactly from uv.lock.
# Tasks run in that environment (@task.external_python), so our libraries (PyIceberg, PyArrow,
# Faker...) can never clash with Airflow's own. The code itself is mounted at run time.
FROM apache/airflow:3.3.2-python3.12

COPY --from=ghcr.io/astral-sh/uv:0.8.14 /uv /usr/local/bin/uv

COPY --chown=airflow:root pyproject.toml uv.lock /opt/lendstack/
RUN cd /opt/lendstack \
    && UV_LINK_MODE=copy uv sync --locked --no-dev --group airflow-task --python /usr/local/bin/python \
    && rm -rf /home/airflow/.cache/uv

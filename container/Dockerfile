# ATBX analysis environment — reproducible, no VM required.
# Build:  docker build -t gitatbx:latest container/
# The image contains only the Python analysis stack; Nextflow itself runs
# on the host and starts one container per task (see conf/profiles.config).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MPLBACKEND=Agg

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libgl1 \
        libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Pin the same versions as environment.yml / pyproject.toml.
RUN pip install \
        "numpy>=1.24" \
        "scipy>=1.10" \
        "polars>=0.20" \
        "pyarrow>=14" \
        "mne>=1.6" \
        "mne-connectivity>=0.7" \
        "mne-nirs>=0.6" \
        "pyxdf>=1.16" \
        "statsmodels>=0.14" \
        "pingouin>=0.5" \
        "neurokit2>=0.2.7"

WORKDIR /work

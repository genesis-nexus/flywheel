# Offline evaluator for the code-context evolve target. Run with --network=none.
# Build from the repository root with the full SHA of the marked revision in the spec:
#   REVISION=REPLACE_WITH_FULL_COMMIT_SHA
#   docker build -f runner/images/evolve-evaluator.Dockerfile \
#     --build-arg EVOLVE_BASE_REVISION="$REVISION" -t "flywheel-evolve-evaluator:$REVISION" .
# Pins installed from evolve/requirements.txt:
# openevolve @ git+https://github.com/algorithmicsuperintelligence/openevolve@73448d715968b3578d8458b16295e827edd2b6bf
# tiktoken==0.12.0
# pyyaml>=6.0
FROM python:3.12-slim-bookworm
ARG EVOLVE_BASE_REVISION
RUN test -n "$EVOLVE_BASE_REVISION" || (echo 'EVOLVE_BASE_REVISION is required' >&2; exit 1)
# Keep the image's Python visible even with the evaluator's scrubbed PATH.
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/local/bin/python3 /usr/bin/python3
RUN git clone https://github.com/genesis-nexus/flywheel.git /opt/evolve/base \
    && git -C /opt/evolve/base checkout --detach "$EVOLVE_BASE_REVISION" \
    && test "$(git -C /opt/evolve/base rev-parse HEAD)" = "$EVOLVE_BASE_REVISION" \
    && git -C /opt/evolve/base cat-file -e 'a37a1275fd17d094d418211c6392641a9664044d^{commit}'
COPY evolve/requirements.txt /opt/evolve/requirements.txt
RUN pip install --no-cache-dir -r /opt/evolve/requirements.txt
RUN PYTHONPATH=/opt/evolve/base/src python -c "from codecontext import tokens; tokens.download_vocabulary('/opt/evolve/vocab')"
COPY evolve/score.py /opt/evolve/score.py
COPY evolve/score_world.py /opt/evolve/score_world.py

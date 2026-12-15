# The stranger testers' image: tools a newcomer would have, and nothing of Sentinel's.
# Testers install Sentinel themselves from the link they are given.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git curl ca-certificates postgresql-client nodejs npm \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g @anthropic-ai/claude-code \
 && npm cache clean --force

# Claude Code refuses to bypass permissions as root; the container itself is the boundary.
RUN useradd --create-home --uid 1000 tester && mkdir -p /work && chown tester:tester /work
COPY --chmod=0755 check_isolation.sh /usr/local/bin/check_isolation.sh
USER tester
WORKDIR /work
ENV PATH="/home/tester/.local/bin:${PATH}"

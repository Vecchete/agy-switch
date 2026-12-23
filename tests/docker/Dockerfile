# A throwaway system to run the tests in: the suites never run on the machine of the person who runs them.
ARG BASE=ubuntu:24.04
FROM ${BASE}
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
# tmux: the sessions of agy come along in their tmux pane.
RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends python3 ca-certificates procps tmux >/dev/null \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --shell /bin/bash tester
USER tester
WORKDIR /home/tester

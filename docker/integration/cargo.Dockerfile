# Bare Debian without a C compiler or Rust: tests/integration/test_real_cargo.py
# bootstraps cargo through the bundled rustup app (which installs gcc first),
# installs a crate through it, then uninstalls rustup and its dependent crate.
FROM debian:stable-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates \
      python3 \
      python3-pip \
      python3-venv \
 && ! command -v cc

WORKDIR /tmp/work

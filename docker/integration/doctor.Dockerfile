# Debian with apt and pipx: tests/integration/test_real_doctor.py installs apps
# for real (apt, pipx, and gitnest bootstrapped through pipx), changes them
# outside Aplet, and checks what `aplet doctor` reports and that its hints fix it.
FROM debian:bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      bash \
      ca-certificates \
      git \
      pipx \
      python3 \
      python3-pip \
      python3-venv

WORKDIR /tmp/work

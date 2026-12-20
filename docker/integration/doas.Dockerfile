# Alpine with OpenDoas and no sudo: a regular user in `wheel` elevates through doas.
# tests/integration/test_real_doas.py writes /etc/doas.conf for each scenario.
FROM alpine:latest

RUN apk add --no-cache \
      bash \
      ca-certificates \
      doas \
      git \
      py3-pip \
      python3 \
 && adduser -D aplet \
 && echo 'aplet:aplet-it-password' | chpasswd \
 && addgroup aplet wheel

WORKDIR /tmp/work

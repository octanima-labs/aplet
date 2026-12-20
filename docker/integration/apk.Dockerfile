FROM alpine:latest

RUN apk add --no-cache \
      bash \
      ca-certificates \
      git \
      py3-pip \
      python3

WORKDIR /tmp/work

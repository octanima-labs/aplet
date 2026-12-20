# Alpine's development branch: apk-tools output changes and package renames show up here first.
FROM alpine:edge

RUN apk add --no-cache \
      bash \
      ca-certificates \
      git \
      py3-pip \
      python3

WORKDIR /tmp/work

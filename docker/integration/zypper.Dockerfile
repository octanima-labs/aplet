FROM opensuse/leap:15.6

# The system python3 is 3.6 and Aplet needs 3.11 or later: the harness's
# `python3 -m venv` gets Python 3.12 through /usr/local/bin, which comes first
# on PATH. zypper does not run on Python.
RUN zypper --non-interactive refresh \
 && zypper --non-interactive install -y \
      bash \
      ca-certificates \
      git \
      python3 \
      python3-pip \
      python312 \
      python312-pip \
 && zypper clean --all \
 && ln -s /usr/bin/python3.12 /usr/local/bin/python3

WORKDIR /tmp/work

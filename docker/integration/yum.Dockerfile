FROM rockylinux:9

# The system python3 is 3.9 and Aplet needs 3.11 or later: the harness's
# `python3 -m venv` gets Python 3.12 through /usr/local/bin, which comes first
# on PATH. yum and dnf keep using the system Python (/usr/libexec/platform-python).
RUN yum install -y \
      bash \
      ca-certificates \
      git \
      python3 \
      python3-pip \
      python3.12 \
      python3.12-pip \
 && yum clean all \
 && ln -s /usr/bin/python3.12 /usr/local/bin/python3

WORKDIR /tmp/work

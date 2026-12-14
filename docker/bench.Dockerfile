# Ready-made bench image: frappe/bench with /workspace already set up (Python, Node,
# bench CLI, `bench init` done, apps fetched and built). BenchDesk starts a new bench
# from it; Docker copies /workspace into the bench's new volume.
#
# From the repo root:
#   (cd agent && python -m benchdesk.prebuild v16-erpnext) > docker/bench.sh
#   docker build -f docker/bench.Dockerfile -t benchdesk-bench:v16-erpnext .

ARG BASE=frappe/bench:latest
FROM ${BASE}
LABEL org.opencontainers.image.title="BenchDesk ready-made bench" \
      org.opencontainers.image.description="Frappe bench with toolchain and apps prebuilt, for BenchDesk" \
      org.opencontainers.image.source="https://github.com/dharm72/benchdesk" \
      org.opencontainers.image.licenses="MIT"
USER root
RUN mkdir -p /workspace && chown frappe:frappe /workspace
COPY --chown=frappe:frappe docker/bench.sh /tmp/bench.sh
USER frappe
WORKDIR /workspace
RUN bash /tmp/bench.sh && rm -f /tmp/bench.sh

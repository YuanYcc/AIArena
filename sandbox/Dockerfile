FROM ubuntu:24.04@sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b
RUN apt-get update && apt-get install -y --no-install-recommends g++ nlohmann-json3-dev     && rm -rf /var/lib/apt/lists/* && mkdir /entry
COPY --chmod=0444 sdk/arena.hpp /usr/local/include/arena.hpp
USER 65532:65532

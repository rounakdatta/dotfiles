#!/usr/bin/env bash
# Tests offload for real, in containers: this one's neighbours "red" and "blue" are the other machines.
#   configs/offload/test_machines.sh [the tests to run]
set -euo pipefail
cd "$(dirname "$(realpath "$0")")"
keys=$(mktemp -d)
ssh-keygen -q -t ed25519 -N '' -C '' -f "$keys/client"
ssh-keygen -q -t ed25519 -N '' -C '' -f "$keys/host"

docker build -q -t offload-test -f - . <<'END'
FROM debian:stable-slim
RUN apt-get update -qq && apt-get install -qqy openssh-server rsync python3 git nodejs procps >/dev/null && useradd -mu 1000 tester
COPY offload.py /usr/local/bin/offload
RUN chmod 755 /usr/local/bin/offload
USER tester
WORKDIR /home/tester
END

docker network create offload-test
for name in red blue; do
  docker run -d --name "$name" --network offload-test --network-alias workers -v "$keys:/keys:ro" offload-test bash -c "
    install -m 600 /keys/host ~/host
    exec /usr/sbin/sshd -D -e -p 2222 -h ~/host -o AuthorizedKeysFile=/keys/client.pub -o StrictModes=no -o UsePAM=no -o MaxSessions=100 \
      -o 'SetEnv=OFFLOAD_NAME=$name PATH=/usr/local/bin:/usr/bin:/bin'"
done
printf '{"workers": "workers:2222", "hostKey": "%s", "key": "~/client", "keepHere": ["~/work"]}' "$(cut -d' ' -f1,2 "$keys/host.pub")" > "$keys/offload.json"
chmod 644 "$keys/client" "$keys/host"  # (only for the containers, whose user is another; they copy them)
docker run --rm --network offload-test -v "$keys:/keys:ro" -v "$PWD:/src:ro" -e OFFLOAD=offload offload-test bash -c '
  install -Dm 644 /keys/offload.json ~/.config/offload.json && install -m 600 /keys/client ~/client
  python3 /src/test_offload.py -v "$@"' - "$@" && ok=0 || ok=$?
docker logs red 2>&1 | grep -viE "accepted|disconnect|listening" | tail -5 || true
docker rm -f red blue > /dev/null; docker network rm offload-test > /dev/null; rm -r "$keys"
exit "$ok"

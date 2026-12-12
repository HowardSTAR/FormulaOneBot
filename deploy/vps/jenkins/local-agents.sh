#!/usr/bin/env bash
# Single-host variant. Run from a root-owned CI installation, never a build workspace.
set -euo pipefail
cd /opt/f1hub-ci
test "$(id -u)" = 0
test -r run-ci.sh && test -r deploy-verified.sh
for user in f1hub-build f1hub-release; do
  test "$(id -Gn "$user")" = "$user"
  test "$(stat -c %a "/home/$user")" = 700
  if runuser -u "$user" -- test -r /var/run/docker.sock; then exit 1; fi
done
uid=$(id -u f1hub-build)
test -S "/run/user/$uid/docker.sock"
umask 022
install -d -m 0700 /var/lib/f1hub-release /etc/f1hub-agents
printf '%s\n' 127.0.0.1:5108/f1hub > repository
cat >/etc/systemd/system/f1hub-agent@.service <<'UNIT'
[Unit]
Description=F1Hub Jenkins agent %i
After=network-online.target docker.service
StartLimitIntervalSec=0

[Service]
User=f1hub-%i
WorkingDirectory=/home/f1hub-%i
LoadCredential=agent.key:/etc/f1hub-agents/%i.key
ExecStart=/usr/bin/java -Xms24m -Xmx144m -jar /opt/f1hub-ci/agent.jar -url http://127.0.0.1:8080/ -webSocket -name f1hub-%i -secret @%d/agent.key -workDir /home/f1hub-%i/agent
Restart=always
RestartSec=10
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=/home/f1hub-%i
InaccessiblePaths=/opt/f1hub /var/run/docker.sock
PrivateTmp=yes
UMask=0077
MemoryMax=384M
CPUQuota=75%

[Install]
WantedBy=multi-user.target
UNIT
install -d /etc/systemd/system/f1hub-agent@build.service.d
cat >/etc/systemd/system/f1hub-agent@build.service.d/docker.conf <<UNIT
[Unit]
After=user@$uid.service
[Service]
Environment=DOCKER_HOST=unix:///run/user/$uid/docker.sock F1HUB_ROOTLESS=1
UNIT
cat >/etc/systemd/system/f1hub-release.socket <<'UNIT'
[Unit]
Description=F1Hub verified release requests
[Socket]
ListenStream=/run/f1hub-release.sock
SocketGroup=f1hub-release
SocketMode=0660
Accept=yes
MaxConnections=1
RemoveOnStop=yes
[Install]
WantedBy=sockets.target
UNIT
cat >/etc/systemd/system/f1hub-release@.service <<'UNIT'
[Unit]
Description=F1Hub verified release
After=docker.service
[Service]
Environment=HOME=/root WORKSPACE=/var/lib/f1hub-release CI_SCRIPTS=/opt/f1hub-ci
Environment=F1HUB_APP_DIR=/opt/f1hub F1HUB_COMPOSE_OVERLAY=deploy/vps/compose.yml
ExecStart=/bin/bash /opt/f1hub-ci/run-ci.sh receive
StandardInput=socket
StandardOutput=socket
StandardError=journal
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
UNIT
systemctl daemon-reload
systemd-analyze verify f1hub-agent@build.service f1hub-agent@release.service f1hub-release.socket f1hub-release@.service
if [[ ${1:-} == start ]]; then
  for kind in build release; do
    test -s "/etc/f1hub-agents/$kind.key"
    install -d -m 0700 -o "f1hub-$kind" -g "f1hub-$kind" "/home/f1hub-$kind/agent"
  done
  systemctl enable --now f1hub-release.socket f1hub-agent@build.service f1hub-agent@release.service
fi

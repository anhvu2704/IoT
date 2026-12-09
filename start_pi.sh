#!/usr/bin/env bash
# Chạy toàn bộ DriverHub trên Raspberry Pi: face_service + backend + frontend + agent.
#   ./start_pi.sh          khởi động (log trong logs/), dashboard ở https://<IP>:3443
#   ./start_pi.sh stop     dừng tất cả
#   ./start_pi.sh agent    chỉ chạy agent (bật giám sát; hoặc khi dashboard đặt ở máy Windows)
#   ./start_pi.sh stop-agent  chỉ tắt agent (tắt giám sát, dashboard vẫn chạy)
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"
LOGS="$ROOT/logs"; mkdir -p "$LOGS"

start() { # name dir command...
  local name=$1 dir=$2; shift 2
  if [ -f "$LOGS/$name.pid" ] && kill -0 "$(cat "$LOGS/$name.pid")" 2>/dev/null; then
    echo "  $name đang chạy (pid $(cat "$LOGS/$name.pid"))"; return
  fi
  # setsid: mỗi dịch vụ một nhóm tiến trình, để stop tắt được cả node con/cháu do npm sinh ra.
  # setsid có thể fork, nên chính tiến trình trong nhóm mới tự ghi PID (= mã nhóm) của nó.
  # exec + chuyển hướng cả subshell: không để lại bash chờ giữ terminal/pipe (treo khi chạy qua ssh hoặc | tail).
  (cd "$dir" && exec setsid bash -c 'echo $$ > "$0"; exec "$@"' "$LOGS/$name.pid" "$@") > "$LOGS/$name.log" 2>&1 < /dev/null &
  echo "  $name -> log: logs/$name.log"
}

stop() { # [names...] (mặc định: tất cả)
  for name in ${@:-agent https frontend backend face_service}; do
    [ -f "$LOGS/$name.pid" ] || continue
    pid=$(cat "$LOGS/$name.pid")
    kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
    rm -f "$LOGS/$name.pid"; echo "  đã dừng $name"
  done
}

# Build lại khi mã nguồn mới hơn bản build (quên build thì dashboard vẫn chạy code cũ).
build_if_stale() { # dir marker sources...
  local dir=$1 marker=$2; shift 2
  if [ ! -f "$dir/$marker" ] || [ -n "$(cd "$dir" && find "$@" -newer "$marker" -type f 2>/dev/null | head -1)" ]; then
    echo "  build $(basename "$dir")..."; (cd "$dir" && npm run build > "$LOGS/build-$(basename "$dir").log" 2>&1) \
      || { echo "Build lỗi, xem logs/build-$(basename "$dir").log"; exit 1; }
  fi
}

wait_port() { # port seconds
  for _ in $(seq "$2"); do ss -ltn | grep -q ":$1 " && return 0; sleep 1; done; return 1
}

case "${1:-all}" in
  stop) stop ;;
  stop-agent) stop agent ;;  # tắt giám sát (camera, cảnh báo, loa), dashboard vẫn chạy
  agent) start agent "$ROOT/IOT_agent" ./run_agent.sh ;;
  all)
    systemctl is-active --quiet mariadb || { echo "MariaDB chưa chạy: sudo systemctl start mariadb"; exit 1; }
    build_if_stale "$ROOT/iotdoan/backend" dist/main.js src package.json
    build_if_stale "$ROOT/iotdoan/frontend" .next/BUILD_ID src next.config.ts package.json
    start face_service "$ROOT/IOT_agent" ./run_face_service.sh
    start backend "$ROOT/iotdoan/backend" npm run start:prod
    start frontend "$ROOT/iotdoan/frontend" npm run start
    # Webcam trình duyệt trên LAN chỉ chạy qua HTTPS. Proxy tự tạo lại chứng chỉ khi IP Pi đổi.
    start https "$ROOT/iotdoan/frontend" node scripts/https-proxy.mjs
    wait_port 3000 30 || echo "  cảnh báo: backend chưa mở cổng 3000, xem logs/backend.log"
    start agent "$ROOT/IOT_agent" ./run_agent.sh
    wait_port 3001 30 || echo "  cảnh báo: frontend chưa mở cổng 3001, xem logs/frontend.log"
    wait_port 3443 15 || { echo "  LỖI: HTTPS chưa chạy, xem logs/https.log"; tail -5 "$LOGS/https.log"; }
    IP=$(hostname -I | cut -d' ' -f1)
    echo "Dashboard: https://$IP:3443  (admin: ad / ad)"
    echo "  Chứng chỉ tự ký: lần đầu bấm Nâng cao -> Tiếp tục truy cập. (http://$IP:3001 vẫn dùng được, nhưng không có webcam)" ;;
  *) echo "Dùng: $0 [all|stop|agent|stop-agent]"; exit 1 ;;
esac

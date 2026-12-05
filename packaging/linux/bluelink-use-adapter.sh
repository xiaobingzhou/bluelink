#!/bin/bash
# 把 BlueLink 切换到指定蓝牙适配器（例如 hci1 独立 dongle），
# 让系统蓝牙（魅族互传等）继续占用内置适配器，互不干扰。
#
# 用法：
#   sudo bluelink-use-adapter.sh           # 列出当前适配器
#   sudo bluelink-use-adapter.sh hci1      # 切换到 hci1（自动选择广播方式）
#   sudo bluelink-use-adapter.sh hci1 bluez     # 强制用 BlueZ 注册广播
#   sudo bluelink-use-adapter.sh hci1 external  # 强制用外部 handle-0 广播
#
# 说明：
#   - hci0（内置 RTL8852BU）必须用 external：该芯片在内核 4.19 下只认 handle 0。
#   - 其他适配器优先用 bluez：让 BlueZ 自己注册广播，兼容 BT4.0 老 dongle。
#   - auto 模式下若 BlueZ 注册失败，会自动回退到 external 再试一次。
set -eu

ADAPTER="${1:-}"
MODE="${2:-auto}"
SERVER_UNIT=/etc/systemd/system/bluelink.service
KEEPALIVE_UNIT=/etc/systemd/system/bluelink-adv-keepalive.service
KEEPALIVE_TIMER=bluelink-adv-keepalive.timer

if [ -z "$ADAPTER" ]; then
  echo "当前蓝牙适配器："
  hciconfig -a 2>/dev/null | grep -E "^hci|BD Address" || echo "未发现适配器"
  echo
  echo "用法：$0 <hciN> [auto|bluez|external]"
  exit 0
fi

if ! [[ "$ADAPTER" =~ ^hci[0-9]+$ ]]; then
  echo "适配器名格式不对：$ADAPTER（应为 hci0、hci1 ...）" >&2
  exit 1
fi

if ! hciconfig "$ADAPTER" >/dev/null 2>&1; then
  echo "找不到适配器 $ADAPTER。先确认 dongle 已插好：" >&2
  hciconfig -a 2>/dev/null | grep -E "^hci" >&2 || true
  exit 1
fi

if ! hciconfig "$ADAPTER" 2>/dev/null | grep -q "UP RUNNING"; then
  echo "启用 $ADAPTER ..."
  hciconfig "$ADAPTER" up
fi

# 内置 RTL 只能用外部广播；其余默认 bluez
if [ "$MODE" = "auto" ]; then
  if [ "$ADAPTER" = "hci0" ]; then MODE=external; else MODE=bluez; fi
fi

apply_server_adapter() {
  if grep -q '^Environment=BLUELINK_ADAPTER=' "$SERVER_UNIT"; then
    sed -i "s|^Environment=BLUELINK_ADAPTER=.*|Environment=BLUELINK_ADAPTER=/org/bluez/${ADAPTER}|" "$SERVER_UNIT"
  else
    sed -i "/^Environment=BLUELINK_NO_ADVERTISE=/a Environment=BLUELINK_ADAPTER=/org/bluez/${ADAPTER}" "$SERVER_UNIT"
  fi
}

set_external_adv() {
  # 外部广播：no_advertise=1，保活脚本指向该适配器，timer 开启
  if grep -q '^Environment=BLUELINK_NO_ADVERTISE=' "$SERVER_UNIT"; then
    sed -i "s|^Environment=BLUELINK_NO_ADVERTISE=.*|Environment=BLUELINK_NO_ADVERTISE=1|" "$SERVER_UNIT"
  else
    sed -i "/^\[Service\]/a Environment=BLUELINK_NO_ADVERTISE=1" "$SERVER_UNIT"
  fi
  if grep -q '^Environment=BLUELINK_ADAPTER_NAME=' "$KEEPALIVE_UNIT"; then
    sed -i "s|^Environment=BLUELINK_ADAPTER_NAME=.*|Environment=BLUELINK_ADAPTER_NAME=${ADAPTER}|" "$KEEPALIVE_UNIT"
  else
    sed -i "/^\[Service\]/a Environment=BLUELINK_ADAPTER_NAME=${ADAPTER}" "$KEEPALIVE_UNIT"
  fi
  systemctl enable "$KEEPALIVE_TIMER" >/dev/null 2>&1 || true
  systemctl restart "$KEEPALIVE_TIMER"
}

set_bluez_adv() {
  # BlueZ 广播：交给服务端注册，关掉外部保活
  if grep -q '^Environment=BLUELINK_NO_ADVERTISE=' "$SERVER_UNIT"; then
    sed -i "s|^Environment=BLUELINK_NO_ADVERTISE=.*|Environment=BLUELINK_NO_ADVERTISE=0|" "$SERVER_UNIT"
  else
    sed -i "/^\[Service\]/a Environment=BLUELINK_NO_ADVERTISE=0" "$SERVER_UNIT"
  fi
  systemctl disable --now "$KEEPALIVE_TIMER" >/dev/null 2>&1 || true
}

advertising_ok() {
  sleep 6
  curl -sk --max-time 5 https://localhost:9443/api/messages 2>/dev/null | \
    python3 -c 'import json,sys; d=json.load(sys.stdin); print("1" if d.get("advertising") else "0")' 2>/dev/null || echo 0
}

echo "切换 BlueLink 到 $ADAPTER（广播方式：$MODE）"
apply_server_adapter

if [ "$MODE" = "external" ]; then
  set_external_adv
else
  set_bluez_adv
fi

systemctl daemon-reload
systemctl restart bluelink.service

if [ "$MODE" = "bluez" ]; then
  if [ "$(advertising_ok)" != "1" ]; then
    echo "BlueZ 注册广播失败，回退到外部 handle-0 广播..."
    set_external_adv
    systemctl daemon-reload
    systemctl restart bluelink.service
    MODE=external
  fi
fi

if [ "$MODE" = "external" ]; then
  sleep 2
  /usr/local/sbin/bluelink-adv-keepalive.sh && echo "外部广播保活执行成功" || \
    echo "外部广播保活执行失败（看 journalctl -t bluelink-adv）"
fi

echo
echo "完成。当前状态："
systemctl is-active bluelink.service
curl -sk --max-time 5 https://localhost:9443/api/messages 2>/dev/null | \
  python3 -c 'import json,sys; d=json.load(sys.stdin); s=d["server"]; print("advertising:",d["advertising"]," short:",s["short_name"]," status:",s.get("ble_status"))' 2>/dev/null || true

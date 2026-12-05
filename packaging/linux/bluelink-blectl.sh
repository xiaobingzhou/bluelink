#!/bin/bash
# BlueLink BLE 连接管理：列出连接 / 断开指定设备 / 断开所有非 BlueLink 连接。
# 用 BlueZ D-Bus 的 Device1.Disconnect（普通用户可调用，无需 root）。
set -u
ADAPTER="${BLUELINK_ADAPTER_NAME:-hci0}"
ACTION="${1:-list}"
BLUELINK_UUID="7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f"

dev_path() {
  local addr="$1"
  echo "/org/bluez/${ADAPTER}/dev_$(echo "$addr" | tr ':' '_')"
}

# 读取当前 LE 连接，输出 "address handle" 列表
le_conns() {
  # hcitool 输出："> LE 68:A4:... handle 26 state 1 lm SLAVE" → $3=地址 $5=handle
  hcitool -i "$ADAPTER" con 2>/dev/null | awk '/LE /{print $3, $5}'
}

# 判断某地址是否暴露 BlueLink GATT 服务
is_bluelink() {
  local addr="$1" dev s u
  dev="$(dev_path "$addr")"
  for s in $(dbus-send --system --print-reply --dest=org.bluez "$dev" \
      org.freedesktop.DBus.Introspectable.Introspect 2>/dev/null \
      | grep -oE 'service[0-9]+'); do
    u=$(dbus-send --system --print-reply --dest=org.bluez "$dev/$s" \
        org.freedesktop.DBus.Properties.Get string:org.bluez.GattService1 string:UUID 2>/dev/null \
        | grep -o "$BLUELINK_UUID" | head -1)
    [ -n "$u" ] && return 0
  done
  return 1
}

disconn_addr() {
  local addr="$1" dev
  dev="$(dev_path "$addr")"
  dbus-send --system --print-reply --dest=org.bluez "$dev" \
    org.bluez.Device1.Disconnect >/dev/null 2>&1
}

case "$ACTION" in
  list)
    echo "address handle bluelink"
    while read -r a h; do
      [ -z "$a" ] && continue
      if is_bluelink "$a"; then b=1; else b=0; fi
      echo "$a $h $b"
    done < <(le_conns)
    ;;
  disconnect)
    ADDR="${2:-}"
    if [ -z "$ADDR" ]; then echo "usage: $0 disconnect <address>"; exit 1; fi
    # 兼容旧调用：传进 handle 数字时，按 handle 反查地址
    if [[ "$ADDR" =~ ^[0-9]+$ ]]; then
      ADDR=$(le_conns | awk -v h="$ADDR" '$2==h{print $1; exit}')
    fi
    [ -z "$ADDR" ] && { echo "未找到该 handle 对应的连接"; exit 1; }
    disconn_addr "$ADDR"
    ;;
  disconnect-foreign)
    n=0
    while read -r a h; do
      [ -z "$a" ] && continue
      if ! is_bluelink "$a"; then
        disconn_addr "$a" && n=$((n+1))
      fi
    done < <(le_conns)
    echo "disconnected=$n"
    ;;
  *)
    echo "usage: $0 {list|disconnect <address|handle>|disconnect-foreign}"
    exit 1
    ;;
esac

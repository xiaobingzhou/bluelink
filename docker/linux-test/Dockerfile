# Linux 模拟测试镜像：私有 D-Bus + 假 org.bluez，不需要真实蓝牙。
#
# 构建（在仓库根目录）：
#   docker build -f docker/linux-test/Dockerfile -t bluelink-linux-test .
# 运行：
#   docker run --rm bluelink-linux-test
#
# 国内拉不到 docker.io 时换基础镜像：
#   docker build -f docker/linux-test/Dockerfile \
#     --build-arg BASE_IMAGE=swr.cn-north-4.myhuaweicloud.com/ddn-k8s/docker.io/library/python:3.12-slim \
#     -t bluelink-linux-test .
ARG BASE_IMAGE=python:3.12-slim
FROM ${BASE_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Debian slim 默认源在国内很慢；构建参数可关掉。
ARG APT_MIRROR=mirrors.tuna.tsinghua.edu.cn
RUN if [ -n "$APT_MIRROR" ] && [ -f /etc/apt/sources.list.d/debian.sources ]; then \
        sed -i "s|deb.debian.org|$APT_MIRROR|g" /etc/apt/sources.list.d/debian.sources; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends dbus \
    && rm -rf /var/lib/apt/lists/*

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
RUN pip install --no-cache-dir -i "$PIP_INDEX_URL" dbus-fast==5.2.0 cryptography==51.0.0

WORKDIR /app
COPY . /app

# dbus-run-session 启动私有会话总线，测试脚本在里面扮演 org.bluez。
# 先跑 GATT 回环，再跑与平台无关的帧/blob 单元测试。
CMD ["sh", "-c", "dbus-run-session -- python docker/linux-test/test_linux_bluez.py && python server/win/test_frame.py && python server/win/test_blob.py && python tests/conformance/test_protocol.py && python tests/conformance/test_multiclient_sim.py"]

#!/bin/sh
# Paperclip 容器的入口：先补上内嵌 PostgreSQL 需要的库链接，再运行传入的命令（镜像自己的入口和命令）。
# docker-compose.yml 和 scripts/it-instance.py 都用它（#34、#46）。
#
# 原因：镜像里的 /app/node_modules 属于构建时的 node 用户（uid 1000）。USER_UID 设为宿主机用户时，镜像的入口脚本
# 只改 node 的 uid，不改 /app；服务器启动时要在内嵌 PostgreSQL 的库目录里创建 libcrypto.so.1、libssl.so.1
# （packages/db/src/embedded-postgres-native.ts），没有写权限就报 EACCES 退出（Paperclip 2026.1117.0，
# 2026.1221.0 相同）。这里以 root 按服务器同样的规则先建好链接，目录本身保持 node 只读；链接已存在时服务器跳过。
set -eu
for dir in /app/node_modules/.pnpm/embedded-postgres@*/node_modules/@embedded-postgres/linux-*/native/lib; do
  [ -d "$dir" ] || continue
  for lib in "$dir"/lib*.so.*; do
    [ -f "$lib" ] && [ ! -L "$lib" ] || continue
    name=${lib##*/}
    alias=$(printf '%s\n' "$name" | sed -nE 's/^(lib.+\.so\.[0-9]+)\.[0-9]+(\.[0-9]+)?$/\1/p')
    if [ -n "$alias" ] && [ ! -e "$dir/$alias" ]; then
      ln -s "$name" "$dir/$alias"
    fi
  done
done
exec "$@"

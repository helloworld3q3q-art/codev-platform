#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
unset PYTHONPATH PYTHONHOME
export PYTHONNOUSERSITE=1
export PYTHONDONTWRITEBYTECODE=1

# 旧全量部署入口已退役。日常应用更新统一使用 runtime promote。
readonly PRODUCTION_REMOTE="upstream"
readonly PRODUCTION_BRANCH="dev"
readonly PRODUCTION_TARGET="refs/remotes/${PRODUCTION_REMOTE}/${PRODUCTION_BRANCH}"
readonly RUNTIME_ROOT="/var/lib/codev-platform/runtime"

log() {
  printf '[正式部署] %s\n' "$*"
}

fail() {
  printf '[正式部署][失败] %s\n' "$*" >&2
  exit 1
}

usage() {
  cat <<'EOF'
用法：
  sudo bash scripts/install-wsl-runtime.sh --help

该旧全量部署入口已退役，不再生成部署计划、迁移数据库、构建依赖 base 或重建索引。

日常代码发布统一使用：
  sudo codev-platform runtime promote \
    --target-revision <40位SHA> \
    --repo /home/dev/work/codev-platform \
    --service-user dev \
    --runtime-root /var/lib/codev-platform/runtime

目标提交必须属于 upstream/dev 受信历史；github.com 禁止作为生产远端；服务仓必须干净并已快进到该提交。
EOF
}

main() {
  case "${1:-}" in
    -h|--help)
      (($# == 1)) || fail "帮助入口不接受额外参数"
      usage
      exit 0
      ;;
    "")
      fail "旧全量部署入口已退役，请改用 runtime promote"
      ;;
    *)
      fail "旧全量部署入口已退役，请改用 runtime promote"
      ;;
  esac
}

trap 'printf "[正式部署][失败] 第 %s 行执行失败\n" "$LINENO" >&2' ERR
main "$@"

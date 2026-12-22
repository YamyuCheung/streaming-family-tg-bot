#!/usr/bin/env bash
set -euo pipefail

# Netflix & Disney+ 合租管理机器人 —— 新手小白中文交互式配置向导
# 用法：sudo bash configure.sh   (本地模式：BOT_ENV_PATH=./env bash configure.sh)

ENV_FILE="${BOT_ENV_PATH:-/etc/netflix-tg-bot/env}"
ENV_DIR="$(dirname "$ENV_FILE")"

echo "================================================================"
echo "  🎬 Netflix & Disney+ 合租机器人 · 新手中文配置向导"
echo "================================================================"
echo "本向导会一步步引导你填写配置，自动生成：${ENV_FILE}"
echo "提示：不需要的功能直接回车跳过即可，以后随时可重新运行本向导修改。"
echo ""

ask_required() {
  local prompt="$1"
  local val=""
  while true; do
    read -r -p "$prompt" val
    val="$(printf '%s' "$val" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
    if [[ -n "$val" ]]; then
      printf '%s' "$val"
      return 0
    fi
    echo "  ⚠️ 这一项为必填，不能为空，请重新输入。" >&2
  done
}

ask_optional() {
  local prompt="$1"
  local def="${2:-}"
  local val=""
  read -r -p "$prompt" val
  val="$(printf '%s' "$val" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
  if [[ -z "$val" ]]; then
    printf '%s' "$def"
  else
    printf '%s' "$val"
  fi
}

ask_yes_no() {
  local prompt="$1"
  local def="${2:-N}"
  local ans=""
  read -r -p "$prompt" ans
  ans="$(printf '%s' "$ans" | tr '[:upper:]' '[:lower:]')"
  if [[ -z "$ans" ]]; then
    [[ "$def" == "Y" || "$def" == "y" ]]
    return $?
  fi
  [[ "$ans" == "y" || "$ans" == "yes" ]]
}

choose_imap_provider() {
  local label="$1"
  local def_host="$2"
  echo "" >&2
  echo "请选择【${label}】使用的邮箱服务商：" >&2
  echo "  1) GMX 邮箱       (imap.gmx.com:993)" >&2
  echo "  2) Gmail 邮箱     (imap.gmail.com:993，需用 16 位应用专用密码)" >&2
  echo "  3) iCloud 邮箱    (imap.mail.me.com:993，需用 Apple App 专用密码)" >&2
  echo "  4) Outlook/Hotmail(outlook.office365.com:993)" >&2
  echo "  5) QQ 邮箱        (imap.qq.com:993，需用 16 位 IMAP 授权码)" >&2
  echo "  6) 其他邮箱（手动输入 IMAP 服务器）" >&2
  local ch=""
  read -r -p "输入序号 [直接回车默认 ${def_host}]: " ch
  case "$ch" in
    1) echo "imap.gmx.com|993" ;;
    2) echo "imap.gmail.com|993" ;;
    3) echo "imap.mail.me.com|993" ;;
    4) echo "outlook.office365.com|993" ;;
    5) echo "imap.qq.com|993" ;;
    6)
      local h p
      h="$(ask_required "请输入 IMAP 服务器地址（如 imap.example.com）：")"
      p="$(ask_optional "请输入 IMAP 端口 [默认 993]：" "993")"
      echo "${h}|${p}"
      ;;
    *) echo "${def_host}|993" ;;
  esac
}

echo "【第 1 部分：Telegram 机器人基础信息（必填）】"
echo "  • Bot Token 从 Telegram 搜 @BotFather 发 /newbot 获取"
echo "  • 车主数字 ID 从 Telegram 搜 @userinfobot 点 Start 获取"
echo ""

TG_BOT_TOKEN="$(ask_required "1. 请输入 TG_BOT_TOKEN（形如 123456:ABC...）：")"
while true; do
  TG_OWNER_CHAT_ID="$(ask_required "2. 请输入车主 Telegram 数字 ID（纯数字，如 123456789）：")"
  if [[ "$TG_OWNER_CHAT_ID" =~ ^[0-9]+$ ]]; then
    break
  fi
  echo "  ⚠️ 必须是纯数字 ID（不要填 @用户名），可私聊 @userinfobot 获取。"
done
TG_OWNER_USERNAME="$(ask_optional "3. （可选）你的 Telegram 用户名（不含 @，直接回车可跳过）：" "")"
TG_OWNER_USERNAME="${TG_OWNER_USERNAME#@}"
DEFAULT_QUARTER_PRICE="$(ask_optional "4. 默认季付价格（元/季，直接回车默认 55）：" "55")"
DEFAULT_GRACE_DAYS="$(ask_optional "5. 默认到期宽限天数（直接回车默认 3 天）：" "3")"

CAR1_IMAP_HOST="imap.gmx.com"
CAR1_IMAP_PORT="993"
CAR1_IMAP_EMAIL=""
CAR1_IMAP_PASSWORD=""

echo ""
echo "【第 2 部分：Netflix 1 号车邮箱（用于自动转发验证码）】"
if ask_yes_no "是否现在配置 Netflix 1 号车邮箱？[Y/n]: " "Y"; then
  IFS='|' read -r CAR1_IMAP_HOST CAR1_IMAP_PORT <<< "$(choose_imap_provider "Netflix 1 号车" "imap.gmx.com")"
  CAR1_IMAP_EMAIL="$(ask_required "请输入 Netflix 1 号车邮箱地址：")"
  CAR1_IMAP_PASSWORD="$(ask_required "请输入该邮箱的 IMAP 密码 / 应用专用密码：")"
fi

CAR2_IMAP_HOST="imap.mail.me.com"
CAR2_IMAP_PORT="993"
CAR2_IMAP_EMAIL=""
CAR2_IMAP_PASSWORD=""

echo ""
echo "【第 3 部分：Netflix 2 号车邮箱（可选，只有 1 辆车直接回车跳过）】"
if ask_yes_no "是否配置第 2 辆 Netflix 合租车邮箱？[y/N]: " "N"; then
  IFS='|' read -r CAR2_IMAP_HOST CAR2_IMAP_PORT <<< "$(choose_imap_provider "Netflix 2 号车" "imap.mail.me.com")"
  CAR2_IMAP_EMAIL="$(ask_required "请输入 Netflix 2 号车邮箱地址：")"
  CAR2_IMAP_PASSWORD="$(ask_required "请输入该邮箱的 IMAP 密码 / 应用专用密码：")"
fi

DISNEY_IMAP_HOST="imap.gmail.com"
DISNEY_IMAP_PORT="993"
DISNEY_IMAP_EMAIL=""
DISNEY_IMAP_PASSWORD=""
DISNEY_ALLOWED_COUNTRY="SG"

echo ""
echo "【第 4 部分：Disney+ 实名领码与风控通道（可选，不用直接回车跳过）】"
if ask_yes_no "是否启用 Disney+ 实名领码与登录地核验？[y/N]: " "N"; then
  IFS='|' read -r DISNEY_IMAP_HOST DISNEY_IMAP_PORT <<< "$(choose_imap_provider "Disney+" "imap.gmail.com")"
  DISNEY_IMAP_EMAIL="$(ask_required "请输入 Disney+ 绑定邮箱地址：")"
  DISNEY_IMAP_PASSWORD="$(ask_required "请输入该邮箱的 IMAP 密码 / 应用专用密码：")"
  echo ""
  echo "请选择 Disney+ 要求的登录地区（非该地区登录会自动在群内警告）："
  echo "  1) 新加坡 SG（默认）"
  echo "  2) 香港 HK"
  echo "  3) 日本 JP"
  echo "  4) 台湾 TW"
  echo "  5) 土耳其 TR"
  echo "  6) 不限制地区 ANY（关闭跨区告警）"
  echo "  7) 其他国家代码"
  read -r -p "输入序号 [默认 1]: " dreg
  case "$dreg" in
    2) DISNEY_ALLOWED_COUNTRY="HK" ;;
    3) DISNEY_ALLOWED_COUNTRY="JP" ;;
    4) DISNEY_ALLOWED_COUNTRY="TW" ;;
    5) DISNEY_ALLOWED_COUNTRY="TR" ;;
    6) DISNEY_ALLOWED_COUNTRY="ANY" ;;
    7) DISNEY_ALLOWED_COUNTRY="$(ask_required "请输入 2 位大写国家代码（如 US / GB）：")" ;;
    *) DISNEY_ALLOWED_COUNTRY="SG" ;;
  esac
fi

mkdir -p "$ENV_DIR"
if [[ -f "$ENV_FILE" ]]; then
  cp "$ENV_FILE" "${ENV_FILE}.bak.$(date +%Y%m%d%H%M%S)"
  echo ""
  echo "ℹ️ 已自动备份旧配置文件。"
fi

# 使用 printf 安全逐行写入（避免密码中含 $ 或特殊符号被展开）
{
  echo "# 由 configure.sh 向导自动生成（权限 600）"
  printf 'TG_BOT_TOKEN=%s\n' "$TG_BOT_TOKEN"
  printf 'TG_OWNER_CHAT_ID=%s\n' "$TG_OWNER_CHAT_ID"
  printf 'TG_OWNER_USERNAME=%s\n' "$TG_OWNER_USERNAME"
  echo "TG_BOT_USERNAME="
  printf 'DEFAULT_QUARTER_PRICE=%s\n' "$DEFAULT_QUARTER_PRICE"
  printf 'DEFAULT_GRACE_DAYS=%s\n' "$DEFAULT_GRACE_DAYS"
  echo "BOT_TIMEZONE_OFFSET_HOURS=8"
  echo ""
  echo "# Netflix 1 号车"
  printf 'CAR1_IMAP_HOST=%s\n' "$CAR1_IMAP_HOST"
  printf 'CAR1_IMAP_PORT=%s\n' "$CAR1_IMAP_PORT"
  printf 'CAR1_IMAP_EMAIL=%s\n' "$CAR1_IMAP_EMAIL"
  printf 'CAR1_IMAP_PASSWORD=%s\n' "$CAR1_IMAP_PASSWORD"
  echo "POLL_INTERVAL_SEC=10"
  echo "TG_GROUP_CHAT_ID="
  echo ""
  echo "# Netflix 2 号车（留空即禁用）"
  printf 'CAR2_IMAP_HOST=%s\n' "$CAR2_IMAP_HOST"
  printf 'CAR2_IMAP_PORT=%s\n' "$CAR2_IMAP_PORT"
  printf 'CAR2_IMAP_EMAIL=%s\n' "$CAR2_IMAP_EMAIL"
  printf 'CAR2_IMAP_PASSWORD=%s\n' "$CAR2_IMAP_PASSWORD"
  echo "TG_CAR2_GROUP_CHAT_ID="
  echo ""
  echo "# Disney+ 通道（留空即禁用）"
  printf 'DISNEY_IMAP_HOST=%s\n' "$DISNEY_IMAP_HOST"
  printf 'DISNEY_IMAP_PORT=%s\n' "$DISNEY_IMAP_PORT"
  printf 'DISNEY_IMAP_EMAIL=%s\n' "$DISNEY_IMAP_EMAIL"
  printf 'DISNEY_IMAP_PASSWORD=%s\n' "$DISNEY_IMAP_PASSWORD"
  echo "DISNEY_POLL_INTERVAL_SEC=10"
  echo "TG_DISNEY_GROUP_CHAT_ID="
  printf 'DISNEY_ALLOWED_COUNTRY=%s\n' "$DISNEY_ALLOWED_COUNTRY"
  echo "DISNEY_ALLOWED_COUNTRY_LABEL="
  echo ""
  echo "# 可选：支付宝截图自动验真（留空即使用人工一键确认按钮）"
  echo "ALIPAY_VERIFY_URL="
  echo "ALIPAY_VERIFY_TOKEN="
  echo "ALIPAY_MAX_AGE_DAYS=14"
} > "$ENV_FILE"

chmod 600 "$ENV_FILE"
echo ""
echo "✅ 配置已安全写入：${ENV_FILE}"

if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files netflix-tg-bot.service >/dev/null 2>&1; then
  if ask_yes_no "是否现在立即启动 / 重启机器人服务？[Y/n]: " "Y"; then
    systemctl restart netflix-tg-bot
    sleep 2
    echo ""
    echo "==> 服务状态："
    systemctl --no-pager -l status netflix-tg-bot | head -n 18 || true
    echo ""
    echo "🎉 启动完成！现在去 Telegram："
    echo "  1. 把机器人拉进 Netflix 群并设为管理员，在群里发：/bindgroup 1"
    echo "  2. 私聊机器人发：/status 检查邮箱是否显示 connected"
    echo "  3. 查看实时日志命令：journalctl -u netflix-tg-bot -f"
  fi
else
  echo ""
  echo "👉 如用 Docker 运行，请执行：docker compose up -d --build"
  echo "👉 如直接本地运行，请执行：BOT_ENV_PATH=${ENV_FILE} BOT_DATA_DIR=./data python3 -u bot.py"
fi

#!/usr/bin/env bash
set -euo pipefail

# Netflix & Disney+ 合租管理 Bot 一键安装脚本 (Debian / Ubuntu)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="/opt/netflix-tg-bot"
CONF_DIR="/etc/netflix-tg-bot"
DATA_DIR="/var/lib/netflix-tg-bot"
SERVICE_FILE="/etc/systemd/system/netflix-tg-bot.service"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "请使用 root 权限运行：sudo bash install.sh"
  exit 1
fi

echo "==> [1/4] 检查 Python 3 环境..."
if ! command -v python3 >/dev/null 2>&1; then
  echo "未找到 python3，请先安装 python3（apt-get install -y python3）"
  exit 1
fi
python3 --version

if [[ "${INSTALL_OCR:-0}" == "1" ]]; then
  echo "==> [可选] 安装支付宝截图自动验真 OCR 依赖 (tesseract-ocr + python3-pil)..."
  apt-get update -qq
  apt-get install -y -qq tesseract-ocr python3-pil
else
  echo "    提示：基础功能纯 Python 标准库零依赖；如需启用支付宝截图 OCR 自动验真，可运行：INSTALL_OCR=1 bash install.sh"
fi

echo "==> [2/4] 复制程序文件至 ${APP_DIR}..."
install -d -m 755 "${APP_DIR}" "${DATA_DIR}"
install -d -m 700 "${CONF_DIR}"
install -m 755 "${SCRIPT_DIR}/bot.py" "${APP_DIR}/bot.py"
install -m 755 "${SCRIPT_DIR}/carpool.py" "${APP_DIR}/carpool.py"
if [[ -f "${SCRIPT_DIR}/configure.sh" ]]; then
  install -m 755 "${SCRIPT_DIR}/configure.sh" "${APP_DIR}/configure.sh"
fi

echo "==> [3/4] 初始化配置模板..."
if [[ ! -f "${CONF_DIR}/env" ]]; then
  install -m 600 "${SCRIPT_DIR}/env.example" "${CONF_DIR}/env"
  echo "    已创建配置文件：${CONF_DIR}/env"
else
  echo "    检测到已有配置 ${CONF_DIR}/env，已保留不覆盖。"
fi
if [[ ! -f "${CONF_DIR}/cars_init.example.json" ]]; then
  install -m 600 "${SCRIPT_DIR}/cars_init.example.json" "${CONF_DIR}/cars_init.example.json"
fi

echo "==> [4/4] 安装 systemd 服务..."
install -m 644 "${SCRIPT_DIR}/systemd/netflix-tg-bot.service" "${SERVICE_FILE}"
systemctl daemon-reload
systemctl enable netflix-tg-bot.service

echo ""
echo "================================================================="
echo "安装完成！不会编辑配置文件？可以直接运行中文配置向导："
echo "   sudo bash ${APP_DIR}/configure.sh"
echo ""
echo "或手动编辑配置并启动："
echo "1. nano ${CONF_DIR}/env"
echo "2. （可选）放收款二维码到 ${DATA_DIR}/pay_qr.jpg"
echo "3. systemctl restart netflix-tg-bot && journalctl -u netflix-tg-bot -f"
echo "================================================================="

if [[ -t 0 && "${NONINTERACTIVE:-0}" != "1" && -x "${APP_DIR}/configure.sh" ]]; then
  echo ""
  read -r -p "是否现在直接进入【新手中文配置向导】填入 Token 和邮箱？[Y/n]: " run_wiz
  if [[ -z "$run_wiz" || "$run_wiz" =~ ^[Yy]$ ]]; then
    bash "${APP_DIR}/configure.sh"
  fi
fi

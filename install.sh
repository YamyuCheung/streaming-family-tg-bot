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
echo "安装完成！接下来只需 3 步即可上线："
echo "1. 编辑配置文件，填入 TG_BOT_TOKEN、TG_OWNER_CHAT_ID 与邮箱 IMAP："
echo "   nano ${CONF_DIR}/env"
echo "2. （可选）放一张你的收款二维码图片到："
echo "   ${DATA_DIR}/pay_qr.jpg"
echo "3. 启动服务并查看日志："
echo "   systemctl restart netflix-tg-bot"
echo "   journalctl -u netflix-tg-bot -f"
echo "================================================================="

# Streaming Family TG Bot

> 🎬 **Netflix & Disney+ 家庭/亲友订阅管理、邮箱验证码智能分流与账号安全风控 Telegram 机器人**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/Dependencies-Zero%20pip%20(Stdlib)-2EA44F)
![Storage](https://img.shields.io/badge/Database-SQLite3-003B57?logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-yellow)

> **⚠️ 合规与免责声明 / Disclaimer**
>
> 本项目是一个开源的自托管自动化工具，用于**家庭或亲友内部订阅的邮箱一次性验证码通知、成员到期提醒及账号防篡改安全告警**，仅供学习交流与个人合规使用。请严格遵守 Netflix、Disney+ 及相关服务提供商的用户协议（Terms of Use），切勿将本项目用于任何商业违规分销或违反当地法律法规的用途；使用者需自行承担部署与使用风险。

**English Summary:** A self-hosted, zero-dependency Python 3 Telegram bot for managing Netflix (multi-group) and Disney+ family/group subscriptions via IMAP + SQLite. Key features include automatic Netflix temporary/sign-in code forwarding, owner-only routing for household update & security alerts, Disney+ real-name `/code` claiming with MyDisney account-takeover OTP hard-blocking & login-region auditing, live-updating pinned renewal notices, grace periods, and one-click payment screenshot verification.

---

## 系统架构

```mermaid
flowchart LR
    subgraph IMAP["独立 IMAP 邮箱监听（按需开启）"]
        M1["Netflix 1号车邮箱<br/>GMX / Gmail / Outlook 等"]
        M2["Netflix 2号车邮箱<br/>iCloud / Gmail 等"]
        M3["Disney+ 邮箱<br/>Gmail 等"]
    end

    subgraph CORE["Bot 核心 (bot.py + carpool.py · 纯标准库)"]
        CLF["邮件分类与安全风控引擎"]
        SCH["每日定时调度<br/>T-20 置顶 / T-7~0 催续 / 宽限移群"]
        PAY["付款截图审批<br/>人工一键按钮 / 可选 OCR+查单"]
        DB[("SQLite<br/>carpool.db")]
    end

    subgraph TG["Telegram 交互"]
        G1["Netflix 1号车群"]
        G2["Netflix 2号车群"]
        GD["Disney+ 群<br/>实名 /code + 违规警告"]
        OWN["车主私聊<br/>安全告警 / 同户更新 / 审批按钮"]
    end

    M1 & M2 --> CLF
    M3 --> CLF
    CLF -- "登录码/临时码" --> G1 & G2
    CLF -- "同户更新/改密告警/高危MyDisney码拦截" --> OWN
    CLF -- "实名 /code 领取 & 登录地核验" --> GD
    SCH --> G1 & G2 & OWN
    PAY <--> OWN
    CLF & SCH & PAY <--> DB
```

---

## 核心特性

### 1. Netflix 验证码智能分流与防互踢（支持双车独立 IMAP）
- **临时存取码 / 一次性登录码**：自动解析 4 位验证码、申请设备与直达验证按钮，精准转发至对应群组。
- **更新同户装置请求**：**仅私发车主**（带直达按钮），杜绝群内误点导致互踢。
- **改密 / 改邮箱 / 变更方案告警**：立即拦截并私聊告警车主，绝不发往群聊。
- **多车完全隔离**：1 号车、2 号车乃至更多车队各自拥有独立的群组、季价（支持老友过渡阶梯价）、宽限期（如 1 / 3 / 7 天）、收款说明与密码库。

### 2. 全自动车位管理、置顶刷新与续费审批
- **智能催续不刷屏**（每日 10:00 检查）：
  - `T-20`：发送收款二维码（可附带截图示例图）并**自动置顶**；每当有人续费，置顶文案**原地实时刷新**剩余名单，全员结清自动取消置顶。
  - `T-7 / T-3 / T-1 / T-0`：仅提醒未续费成员；已私聊开启过 Bot 的成员**仅私聊提醒**，未开启私聊的才在群内 `@`。
  - **宽限期与到期处理**：支持 1~30 天宽限期分级提醒，`T+宽限天数 12:00` 自动移群（可用 `/autokick 车号 on|off` 随时开关，车主自用位永久免疫）。
- **无 `@username` 成员自动识别**：支持通过 TG 显示名提示自动绑定数字 ID，或群主直接回复对方消息 `/bindid` 绑定，提醒时自动高亮提及。
- **付款截图审核（双模式）**：
  - **开箱即用人工一键审批**：成员发送截图自动转发车主私聊，附带 `[✅ 确认到账 · 续 1 季]` `[✅ 续 2 季]` `[❌ 忽略]` 按钮，一点即续期并群内/私聊双发回执。
  - **可选支付宝 OCR 自动验真**：接入自有支付宝当面付只读查单接口后，本地 Tesseract OCR 提取订单号并通过 6 重防伪校验（支付成功、防重复核销、车位有效、时效窗口、金额精确匹配）秒级自动续期。

### 3. Disney+ 实名领码、防改密拦截与地区核验（可选通道）
- **禁止公屏自动甩码**：收到登录一次性验证码先入库缓存，成员必须在群内点击置顶按钮或发 `/code` **实名领取**（内置 90 秒防撞车锁 + 2 分钟实时等码）。
- **硬拦截 MyDisney 账户管理码**：凡是用于 `my.disney.com` 改邮箱/改密/删号的高危 OTP，**直接丢弃不入库、绝不发群**，并立刻私聊告警车主及近期领码人线索。
- **三级领码风控（`smart` / `manual` / `auto`）**：默认 `smart`——正常成员 24h 首次且信用清白自动放行；24h 重复要码、刚登完 15 分钟内又要码或违规惯犯自动转车主私聊一键审批。
- **登录地区合规追踪**：收到 Disney+ `New login` 邮件自动关联 10 分钟内领码人；非规定节点（默认 `SG` 新加坡，可通过 `DISNEY_ALLOWED_COUNTRY` 改成任意国家码或 `ANY` 关闭）自动在群内公开 `@` 警告并抄送车主。

---

## 3 分钟快速部署指南

### 第一步：准备 Telegram Bot（约 1 分钟）

1. **创建机器人**：在 Telegram 私聊 [@BotFather](https://t.me/BotFather)，发送 `/newbot`，按提示起名，获得 `TG_BOT_TOKEN`（形如 `123456:ABC-DEF...`）。
2. **关闭群隐私模式（关键！）**：在 `@BotFather` 发 `/mybots` -> 选择你的机器人 -> `Bot Settings` -> `Group Privacy` -> 选择 **`Turn off`**。
   > *不关隐私模式，机器人无法在群里看到成员上传的付款截图，也无法自动记录成员数字 ID。*
3. **获取你的数字 ID**：私聊 [@userinfobot](https://t.me/userinfobot)，复制返回的纯数字 `Id` 作为 `TG_OWNER_CHAT_ID`。
4. **拉群并给管理权限**：将机器人拉入你的 Netflix 群（以及可选的 Disney+ 群），在群设置里将机器人设为**管理员**：
   - 必备权限：**置顶消息（Pin Messages）**
   - 可选权限：**封禁用户（Ban Users）**（仅启用逾期自动移群时需要）

---

### 第二步：选一种方式部署运行（约 2 分钟）

#### 方式 1：Docker Compose 一键部署（最推荐）

```bash
git clone https://github.com/YamyuCheung/streaming-family-tg-bot.git
cd streaming-family-tg-bot

# 1. 复制配置模板并填写 Bot Token、车主 ID、邮箱 IMAP
cp env.example env
chmod 600 env
nano env

# 2. （可选）放入你的收款二维码，用于发群催续
mkdir -p data
cp /path/to/your_qr.jpg data/pay_qr.jpg

# 3. 启动容器并查看日志
docker compose up -d --build
docker compose logs -f
```

> 如需在 Docker 中启用可选的支付宝截图 OCR 自动验真，将 `docker-compose.yml` 中的 `INSTALL_OCR: "0"` 改为 `"1"` 后重新 `docker compose up -d --build`。

---

#### 方式 2：Linux 服务器 systemd 一键脚本部署（Debian / Ubuntu，常驻内存 ~20MB）

```bash
git clone https://github.com/YamyuCheung/streaming-family-tg-bot.git
cd streaming-family-tg-bot

# 1. 一键安装到 /opt/netflix-tg-bot 并注册 systemd 服务
#    （纯 Python 标准库零依赖；如需启用支付宝截图 OCR 改用 INSTALL_OCR=1 sudo -E bash install.sh）
sudo bash install.sh

# 2. 填写配置文件
sudo nano /etc/netflix-tg-bot/env

# 3. （可选）放入收款二维码与打码截图示例
# sudo cp your_qr.jpg /var/lib/netflix-tg-bot/pay_qr.jpg
# sudo cp your_example.jpg /var/lib/netflix-tg-bot/pay_example.jpg

# 4. 启动并查看实时日志
sudo systemctl restart netflix-tg-bot
sudo journalctl -u netflix-tg-bot -f
```

---

#### 方式 3：本地 / 轻量 VPS 直接跑 Python

```bash
cp env.example .env
nano .env   # 填入 TG_BOT_TOKEN、TG_OWNER_CHAT_ID 等
BOT_ENV_PATH=./.env BOT_DATA_DIR=./data python3 -u bot.py
```

---

### 第三步：常用邮箱 IMAP 参数速查

| 邮箱 | IMAP Host | 端口 | 开启方式 / 密码说明 |
| --- | --- | --- | --- |
| **GMX** | `imap.gmx.com` | `993` | 网页端 Settings -> POP3/IMAP -> 勾选开启 IMAP |
| **Gmail** | `imap.gmail.com` | `993` | 开启两步验证后，在 Google 账号安全页生成 16 位「应用专用密码」 |
| **iCloud** | `imap.mail.me.com` | `993` | 在 [account.apple.com](https://account.apple.com) 生成「App 专用密码」（`xxxx-xxxx-xxxx-xxxx`） |
| **Outlook / Hotmail** | `outlook.office365.com` | `993` | 账户设置开启 IMAP 并使用应用密码 |
| **QQ 邮箱** | `imap.qq.com` | `993` | 设置 -> 账户 -> 开启 IMAP/SMTP 服务，填入 16 位授权码 |

> **提示**：`CAR1_IMAP_*`、`CAR2_IMAP_*`、`DISNEY_IMAP_*` 三个通道完全独立，**哪个不用就留空**，对应线程会自动静默休眠，不会报错。

---

### 第四步：上线后 5 分钟群内初始化

1. **绑定群聊**：
   - 在 Netflix 1 号车群里发送：`/bindgroup 1`
   - 若有 2 号车，在 2 号车群里发送：`/bindgroup 2`（也可先私聊 Bot 用 `/addcar 2 Netflix2号车 45 7` 新建车队）
   - 若用 Disney+，在 Disney+ 群里发送：`/binddisney`，再发 `/disneycard` 发送并置顶一键领码引导卡
2. **录入车位**（二选一）：
   - **批量导入（推荐）**：首次启动前把 `cars_init.example.json` 复制为 `cars_init.json`（Docker 挂载到 `/app/config/cars_init.json`，systemd 放到 `/etc/netflix-tg-bot/cars_init.json`），首次启动自动写入 SQLite。
   - **Telegram 指令录入**：私聊机器人发 `/setseat 1:1 owner 车主`、`/setseat 1:2 @alice Alice 2027-03-31`，或直接让群友在群里发 `/bind` 自助认领，你在私聊点一键确认。
3. **录入密码（仅私聊）**：私聊机器人发 `/setpass 1 你的密码`（仅该车在期成员私聊 `/my` 可见，群聊中永不暴露）。
4. **验收状态**：私聊机器人发 `/status`，确认已开启的 IMAP 通道均为 `connected` 即部署完成！

---

## 完整指令手册

### 成员指令
| 指令 | 说明 |
| --- | --- |
| `/my` | 查看自己的车位、到期时间与续费标准（私聊 Bot 发 `/my` 还可看登录邮箱、密码与车位 PIN） |
| `/bind` | 自助认领或查看车位；`/bind 你的Netflix名字` 提交 Profile 名称核对 |
| `/code` | （仅 Disney+ 群）实名领取 Disney+ 一次性登录验证码 |

### 车主管理指令（仅 `TG_OWNER_CHAT_ID` 可用）
| 分类 | 指令 | 说明 |
| --- | --- | --- |
| **车队绑定** | `/bindgroup [1\|2]` | 在群内发送，绑定为对应车号的 Netflix 群 |
| | `/addcar 车号 名称 [季价] [宽限天数]` | 在线新增车队（自动创建 5 个空位） |
| | `/bindid 车号:车位号 @选中该人` | 给无 `@username` 成员绑定数字 ID（也可直接回复对方消息发 `/bindid 车位号`） |
| **车位账务** | `/seats [车号]` | 查看全部或指定车队车位总览 |
| | `/setseat 车号:车位号 @用户 [名字] [PIN] [YYYY-MM-DD]` | 设置/更换成员（填 `none` 清为空位，填 `owner` 设为车主自用位） |
| | `/setprofile 车号:车位号 名字 [4位PIN]` | 修改 Profile 名称与 4 位 PIN |
| | `/setexpire 车号:车位号 YYYY-MM-DD` | 手动修改到期日 |
| | `/renew 车号:车位号或@用户 [季数=1] [实收金额]` | 手动续费、发回执并实时刷新群置顶名单 |
| | `/setprice 车号 常规季价 [优惠价 优惠截止日]` | 设置季价或老友过渡阶梯价 |
| | `/setgrace 车号 天数` | 设置到期宽限天数（1~30 天） |
| | `/setpay [车号] 新收款说明` | 修改续费收款文案 |
| | `/setpass [车号] 新密码 [notify]` | 仅私聊使用，更新密码（加 `notify` 会私聊通知在期成员） |
| | `/sendqr [车号] [group]` | 私聊预览或发往车友群并置顶收款码 |
| | `/remind [车号]` | 预览提醒排期并触发一次调度检查 |
| | `/ledger [车号]` | 查看最近 15 笔续费账本 |
| | `/autokick [车号] on\|off` | 开关到期自动移群 |
| | `/kick 车号:车位号` | 手动移出逾期成员 |
| **Disney+** | `/binddisney` | 在 Disney+ 群内绑定群聊 |
| | `/disneycard` | 发送并静默置顶一键领码引导卡 |
| | `/disneyauto smart\|manual\|auto` | 切换领码审批模式（智能风控 / 全人工 / 全自动） |
| | `/disneylog [warn]` | 查看登录审计与异常地区违规排行榜 |
| **运维诊断** | `/status` / `/recheck` / `/chatid` | 查看运行状态 / 立即重连全部 IMAP / 查看当前 Chat ID |
| | `/testgroup [车号]` / `/testdisney` | 向对应群发送测试消息 |

---

## 常见问题（FAQ）

<details>
<summary><b>1. 机器人拉进群后，成员发付款截图没反应？</b></summary>

- 检查 `@BotFather` -> `/mybots` -> `Bot Settings` -> `Group Privacy` 是否已设为 **`Turn off`**（改完建议把 Bot 移出群再重新拉入一次，或在群内设为管理员）。
- 群聊中默认只在到期前 20 天内或图片附言包含价格/“续/付/转/截图”等关键词时触发捕获（防止误捕日常斗图）；私聊 Bot 发图则随时捕获。
</details>

<details>
<summary><b>2. 机器人无法置顶收款通知，或到期自动移群失败？</b></summary>

请将机器人设为群管理员，并确认勾选了「置顶消息」权限；自动移群需额外勾选「封禁用户」权限。若群升级为超级群，Bot 会自动迁移保存新的 Chat ID。
</details>

<details>
<summary><b>3. 我只用 Netflix（不想用 Disney+），或者不想接支付宝自动验真怎么办？</b></summary>

- 不用的 IMAP 通道在 `env` 中留空即可，线程会自动处于 `disabled` 状态，零资源占用。
- `ALIPAY_VERIFY_URL` / `ALIPAY_VERIFY_TOKEN` 留空即自动走「收截图 -> 私聊车主一键点按钮确认」，无需安装 Pillow 或 Tesseract。
</details>

<details>
<summary><b>4. 如何备份或迁移到新服务器？</b></summary>

只需备份配置文件（`env`）和整个数据目录（`data/` 或 `/var/lib/netflix-tg-bot/`，内含 `carpool.db`、`state.json`、`pay_qr.jpg`），复制到新机器后启动服务即可无缝接管。
</details>

---

## 可选：支付宝截图自动验真接口规范

如果你拥有自有支付宝当面付商户并希望启用截图秒级自动核验，只需提供一个 HTTPS 只读查单接口并在 `env` 中填写 `ALIPAY_VERIFY_URL` 与 `ALIPAY_VERIFY_TOKEN`：

- **请求**：`POST <ALIPAY_VERIFY_URL>`
  - Header：`Authorization: Bearer <ALIPAY_VERIFY_TOKEN>`
  - Body：`{"trade_no": "2026..."}` 或 `{"out_trade_no": "..."}`
- **响应 JSON**：
  ```json
  {
    "ok": true,
    "found": true,
    "paid": true,
    "trade_no": "20261221220014...",
    "out_trade_no": "ORDER_...",
    "trade_status": "TRADE_SUCCESS",
    "total_amount": "55.00",
    "send_pay_date": "2026-12-21 09:30:00"
  }
  ```

---

## 开发与自测

```bash
# 运行离线自动化测试套件（隔离在临时目录，不联网、不写系统目录）
python3 tests/test_bot.py
```

> 如需在 Fork 后启用 GitHub Actions 自动测试，可将 [docs/github-actions-ci.yml](docs/github-actions-ci.yml) 复制到 `.github/workflows/ci.yml`。

---

## License

本项目基于 [MIT License](LICENSE) 开源。

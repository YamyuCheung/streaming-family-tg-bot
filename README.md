# 🎬 Netflix & Disney+ 合租管理与验证码风控 Telegram 机器人

> 纯 Python 3 标准库实现（**零第三方 pip 依赖**、SQLite 单文件持久化、常驻内存约 20MB），内置**中文交互式配置向导**与**新手零基础保姆级中文教程**，几分钟即可在自己的服务器上线！

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Zero Dependencies](https://img.shields.io/badge/依赖-纯标准库零pip依赖-2EA44F)
![Storage](https://img.shields.io/badge/数据库-SQLite3-003B57?logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-一键部署-2496ED?logo=docker&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-yellow)

> **📖 零基础小白强烈推荐先看这份手把手中文图文步骤手册：**
> 👉 **[《新手小白零基础保姆级部署与使用教程》](docs/小白保姆级部署教程.md)**（从注册机器人、关闭隐私模式、获取 GMX/Gmail/iCloud/QQ 邮箱专用密码，到一条命令启动中文配置向导，全程**不用学 Linux、不用手改配置文件**！）

> **⚠️ 合规与免责声明 / Disclaimer**
>
> 本项目是一个开源的自托管自动化工具，用于**家庭或亲友内部订阅的邮箱一次性验证码通知、成员到期提醒及账号防篡改安全告警**，仅供学习交流与个人合规使用。请严格遵守 Netflix、Disney+ 及相关服务提供商的用户协议（Terms of Use），切勿用于任何商业违规分销或违反当地法律法规的用途；使用者需自行承担部署与使用风险。

---

## 一眼看懂它能帮你干什么

```mermaid
flowchart LR
    subgraph IMAP["独立 IMAP 邮箱监听（按需开启，不用留空）"]
        M1["Netflix 1号车邮箱<br/>GMX / Gmail / Outlook 等"]
        M2["Netflix 2号车邮箱<br/>iCloud / Gmail 等"]
        M3["Disney+ 邮箱<br/>Gmail 等"]
    end

    subgraph CORE["Bot 核心 (bot.py + carpool.py · 零依赖)"]
        CLF["邮件智能分类与安全风控"]
        SCH["每日自动调度<br/>T-20 置顶 / T-7~0 催续 / 宽限处理"]
        PAY["付款截图审批<br/>人工一键按钮 / 可选 OCR 自动验真"]
        DB[("SQLite<br/>carpool.db")]
    end

    subgraph TG["Telegram 群聊与私聊"]
        G1["Netflix 1号车群"]
        G2["Netflix 2号车群"]
        GD["Disney+ 群<br/>实名 /code + 跨区警告"]
        OWN["车主私聊<br/>安全告警 / 同户更新 / 审批按钮"]
    end

    M1 & M2 --> CLF
    M3 --> CLF
    CLF -- "登录码 / 临时存取码" --> G1 & G2
    CLF -- "同户更新 / 改密告警 / 拦截高危MyDisney码" --> OWN
    CLF -- "实名 /code 领取 & 登录地核验" --> GD
    SCH --> G1 & G2 & OWN
    PAY <--> OWN
    CLF & SCH & PAY <--> DB
```

### 核心亮点
1. **Netflix 验证码自动分流 & 防互踢（支持双车独立邮箱）**
   - 自动转发「临时存取码」「一次性登录码」到对应车友群，带 4 位验证码和直达按钮。
   - 「更新同户装置」「修改密码 / 邮箱」等敏感邮件**绝不进群**，仅私发车主报警，杜绝车友误点互踢或盗号。
2. **全自动多车车位管理、置顶实时刷新与一键续费**
   - 支持多辆车独立管理：各自群组、独立季价（含老友优惠过渡阶梯价）、独立宽限期（1~30 天）与独立密码库。
   - `T-20` 自动发收款二维码并置顶；有人续费后**原地刷新**置顶待付名单，全员结清自动取消置顶；`T-7 / T-3 / T-1 / T-0` 优先私聊提醒不刷群。
   - **付款截图审批**：车友发图自动转车主私聊，附带 `[✅ 确认到账 · 续 1 季]` `[✅ 续 2 季]` `[❌ 忽略]` 按钮一点秒续（也支持可选接入自有支付宝当面付接口 + OCR 自动验真）。
   - **无 `@username` 车友自动识别**：支持按显示名提示或回复消息 `/bindid` 绑定数字 ID，到期照样精准 `@` 到本人。
3. **Disney+ 实名领码、硬拦高危改密码与跨区告警（可选）**
   - 禁止公屏自动甩码，成员必须在群内点置顶按钮或发 `/code` **实名领取**（内置 90 秒防撞车锁 + 2 分钟实时等码）。
   - **硬拦截 MyDisney 账户管理验证码**（改邮箱/改密/删号类 OTP 直接丢弃不发群，并立刻私聊告警车主及近期领码线索）。
   - 内置 `smart` / `manual` / `auto` 三级领码风控，并在收到 `New login` 邮件时自动核验登录地区（默认新加坡 `SG`，可自定义任意国家或 `ANY` 关闭），异常地区公开 `@` 警告并抄送车主。

---

## 3 分钟快速部署（新手直接抄作业）

> 第一次部署？强烈建议对照 **[《新手小白零基础保姆级部署与使用教程》](docs/小白保姆级部署教程.md)**，里面有 `@BotFather` 建机器人、关闭隐私模式和各大邮箱开启 IMAP 专用密码的逐步骤说明。

### 第 1 步：Telegram 准备工作
1. 私聊 [@BotFather](https://t.me/BotFather) 发 `/newbot` 创建机器人，保存 **`TG_BOT_TOKEN`**。
2. **必做**：在 `@BotFather` 发 `/mybots` -> 选你的机器人 -> `Bot Settings` -> **`Group Privacy` -> 选 `Turn off`**。
3. 私聊 [@userinfobot](https://t.me/userinfobot) 获取你的纯数字 ID（**`TG_OWNER_CHAT_ID`**）。
4. 把机器人拉进群并**设为管理员**（勾选「置顶消息」；需要逾期自动移群再勾「封禁用户」）。

### 第 2 步：选一种最顺手的方式部署

#### 方式 A：Linux 服务器一键安装 + 中文配置向导（最推荐小白！）
无需手改任何配置文件，复制下面命令到 Debian / Ubuntu 服务器终端运行，按中文提示粘贴 Token 和邮箱即可自动启动：

```bash
apt-get update -qq && apt-get install -y -qq git python3 && \
git clone https://github.com/YamyuCheung/streaming-family-tg-bot.git /opt/streaming-family-tg-bot-src && \
cd /opt/streaming-family-tg-bot-src && \
bash install.sh
```

> 之后随时可以运行 `sudo bash /opt/netflix-tg-bot/configure.sh` 重新打开中文配置向导修改邮箱或密码；看实时日志运行 `sudo journalctl -u netflix-tg-bot -f`。

#### 方式 B：Docker Compose 一键部署

```bash
git clone https://github.com/YamyuCheung/streaming-family-tg-bot.git
cd streaming-family-tg-bot

# 方式 1：用中文交互向导自动生成 env 文件（推荐）
BOT_ENV_PATH=./env bash configure.sh
# 方式 2：或手动复制编辑：cp env.example env && nano env

# （可选）放一张你的收款二维码到 data/pay_qr.jpg
mkdir -p data

# 启动容器并查看日志
docker compose up -d --build
docker compose logs -f
```

#### 方式 C：本地 / 轻量环境直接跑 Python

```bash
git clone https://github.com/YamyuCheung/streaming-family-tg-bot.git
cd streaming-family-tg-bot
BOT_ENV_PATH=./.env bash configure.sh
BOT_ENV_PATH=./.env BOT_DATA_DIR=./data python3 -u bot.py
```

---

### 第 3 步：常用邮箱 IMAP 参数速查

| 邮箱 | IMAP 服务器 | 端口 | 密码说明 |
| --- | --- | --- | --- |
| **GMX** | `imap.gmx.com` | `993` | 网页端 Settings -> POP3/IMAP 勾选开启后，填登录密码 |
| **Gmail** | `imap.gmail.com` | `993` | 开启两步验证后，填 16 位「应用专用密码」 |
| **iCloud** | `imap.mail.me.com` | `993` | 在 account.apple.com 生成「App 专用密码」（`xxxx-xxxx-xxxx-xxxx`） |
| **Outlook / Hotmail** | `outlook.office365.com` | `993` | 开启 IMAP 并使用应用密码 |
| **QQ 邮箱** | `imap.qq.com` | `993` | 设置 -> 账户开启 IMAP 服务，填 16 位授权码 |

> 三个邮箱通道（Netflix 1 号车 / 2 号车 / Disney+）互相独立，**不用的直接留空**即自动关闭。

---

### 第 4 步：上线后 3 分钟群内绑定

1. 在 Netflix 1 号车群里发：`/bindgroup 1`（有 2 号车就进 2 号车群发 `/bindgroup 2`）。
2. 私聊机器人发：`/status`，确认邮箱状态为 `connected`。
3. 录入车位：让车友在群里发 `/bind` 自助认领（你私聊一键点确认），或私聊用 `/setseat 1:2 @用户名 头像名 2027-03-31` 直接录入。
4. 私聊机器人发：`/setpass 1 你的Netflix密码`（仅该车在期车友私聊 `/my` 可见，群聊永不暴露）。
5. （可选）在 Disney+ 群里先发 `/binddisney`，再发 `/disneycard` 发送并置顶一键领码卡。

---

## 常用指令速查表

### 车友指令
| 指令 | 作用 |
| --- | --- |
| `/my` | 查看自己的车位、到期日与费用（私聊 Bot 发 `/my` 还能看账号密码与车位 PIN） |
| `/bind` | 自助认领或查看车位；`/bind 你的Netflix名字` 提交 Profile 改名核对 |
| `/code` | （仅 Disney+ 群）实名领取 Disney+ 一次性登录验证码 |

### 车主管理指令（仅 `TG_OWNER_CHAT_ID` 可用）
| 分类 | 指令 | 说明 |
| --- | --- | --- |
| **建车与绑定** | `/bindgroup [1\|2]` | 在群内发送，把当前群绑定为对应编号的 Netflix 群 |
| | `/addcar 车号 名称 [季价] [宽限天数]` | 在线新增一辆车（自动创建 5 个空位） |
| | `/bindid 车号:车位号 @选中该人` | 给无 `@username` 车友绑定数字 ID（也可群内回复 TA 的消息发 `/bindid 车位号`） |
| **车位与账务** | `/seats [车号]` | 查看车队车位总览 |
| | `/setseat 车号:车位号 @用户 [头像名] [PIN] [YYYY-MM-DD]` | 设置/换人（填 `none` 清空位，填 `owner` 设车主自用位） |
| | `/setprofile 车号:车位号 头像名 [4位PIN]` | 修改 Profile 名称与 PIN |
| | `/setexpire 车号:车位号 YYYY-MM-DD` | 修改到期日期 |
| | `/renew 车号:车位号或@用户 [季数=1] [实收金额]` | 手动续费、发回执并原地刷新置顶名单 |
| | `/setprice 车号 常规价 [优惠价 优惠截止日]` | 修改季价或设置老友过渡阶梯价 |
| | `/setgrace 车号 天数` | 修改到期宽限天数（1~30 天） |
| | `/setpay [车号] 新文案` | 修改收款说明文案 |
| | `/setpass [车号] 新密码 [notify]` | 仅私聊使用，更新账号密码（加 `notify` 会通知在期车友） |
| | `/sendqr [车号] [group]` | 私聊预览或发往群内并置顶收款二维码 |
| | `/remind [车号]` / `/ledger [车号]` | 预览提醒排期 / 查看最近 15 条续费账本 |
| | `/autokick [车号] on\|off` / `/kick 车号:车位号` | 开关自动移群 / 手动移出逾期车友 |
| **Disney+** | `/binddisney` / `/disneycard` | 绑定 Disney+ 群 / 发送并置顶一键领码引导卡 |
| | `/disneyauto smart\|manual\|auto` | 切换领码审批模式（智能风控 / 全人工 / 全自动） |
| | `/disneylog [warn]` | 查看登录审计与跨区违规统计 |
| **运维诊断** | `/status` / `/recheck` / `/chatid` | 查看状态 / 立即重连全部 IMAP / 查看当前 Chat ID |

---

## 常见问题（FAQ）

<details>
<summary><b>1. 机器人拉进群后，车友发付款截图没反应？</b></summary>

请到 `@BotFather` -> `/mybots` -> 选你的机器人 -> `Bot Settings` -> **`Group Privacy` 设为 `Turn off`**，改完把机器人移出群再重新拉入一次即可。另外群内默认只在到期前 20 天内或附言含“续/付/转/截图/价格数字”时捕获；私聊 Bot 发图随时捕获。
</details>

<details>
<summary><b>2. 机器人无法置顶通知，或者到期自动移群失败？</b></summary>

请将机器人设为群管理员，并打开「置顶消息」权限；自动移群需额外打开「封禁用户」权限。如果不想自动踢人，私聊发 `/autokick 1 off` 即可关闭。
</details>

<details>
<summary><b>3. 我只用 Netflix 不用 Disney+，或者不想折腾支付宝自动查单怎么办？</b></summary>

完全没问题！不用的邮箱通道留空即自动关闭；支付宝查单接口留空即默认使用「收到截图 -> 私聊车主一键点按钮确认续费」，无需安装 Pillow 或 Tesseract。
</details>

<details>
<summary><b>4. 如何备份迁移、升级或卸载？</b></summary>

全部复制即用的运维命令都整理在 **[《小白保姆级部署教程》第 6 节](docs/小白保姆级部署教程.md#6-日常运维常用命令直接复制粘贴)** 里。
</details>

---

## 高级可选：支付宝截图自动验真接口规范

如果你拥有自有支付宝当面付商户并希望实现“账单截图秒级自动核验续期”，只需在 `env` 中填写 `ALIPAY_VERIFY_URL` 与 `ALIPAY_VERIFY_TOKEN`（并在安装时设置 `INSTALL_OCR=1`），接口协议如下：

- **请求**：`POST <ALIPAY_VERIFY_URL>`，Header 带 `Authorization: Bearer <ALIPAY_VERIFY_TOKEN>`，Body 为 `{"trade_no": "..."}` 或 `{"out_trade_no": "..."}`
- **返回 JSON**：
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

## 开发与离线自测

```bash
python3 tests/test_bot.py
```

> 如需在 Fork 后启用 GitHub Actions 自动测试，可将 [docs/github-actions-ci.yml](docs/github-actions-ci.yml) 复制到 `.github/workflows/ci.yml`。

<details>
<summary><b>English Summary</b></summary>

A self-hosted, zero-dependency Python 3 Telegram bot for managing Netflix (multi-group) and Disney+ family/group subscriptions via IMAP + SQLite. Features include automatic Netflix temporary/sign-in code forwarding, owner-only routing for household update & security alerts, Disney+ real-name `/code` claiming with MyDisney account-takeover OTP hard-blocking & region auditing, live-updating pinned renewal notices, grace periods, an interactive setup wizard (`configure.sh`), Docker Compose support, and one-click payment screenshot approval.
</details>

---

## License

本项目基于 [MIT License](LICENSE) 开源。

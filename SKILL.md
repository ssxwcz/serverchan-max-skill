---
name: serverchan-max
description: 通过 Server酱 Max（SCMax，max.ft07.com，SendKey 形如 scx-...）向用户手机推送消息通知。当用户要求「用 Server酱 通知我」「推送到我手机」「长任务/编译/测试完成后通知我」，或长耗时任务结束、批量任务完成、遇到失败/异常、需要用户拍板确认时使用。严格遵循 SCMax 新版 /v1/send 接口与 24h 防火墙限流、降噪合并、凭证安全规则。
---

# Server酱 Max（SCMax）手机推送通知

严格使用 Server酱 Max **新版接口**（`POST https://<uid>.max.ft07.com/v1/send`，`Authorization: Bearer` 头 + JSON Body），脚本位于本 skill 目录的 `scripts/scmax_notify.py`（Python 3 标准库零依赖）。

## 安全红线（必须遵守）

- **绝不硬编码、绝不 echo / print / log `SERVERCHAN_SENDKEY`**，绝不让密钥出现在命令行参数或输出文本中。
- **绝不提交 `.env` 到 Git**（本 skill 的 `.gitignore` 已忽略 `.env`）。
- 不要把本 skill 的脚本或密钥复制进当前项目的公开仓库中。

## 首次检查与配置 `.env`（方案 A：缺 Key 时主动索取并落盘）

脚本读取密钥的优先级：
1. 当前环境变量 `SERVERCHAN_SENDKEY`
2. 本 skill 根目录下的 `.env` 文件（`scripts/` 的上一级目录，例如 `<skill_dir>/.env`）

**首次执行前先做检查（不会输出密钥内容，只检查格式与所属 uid）：** 把下面的 `SKILL_DIR` 设为本 `SKILL.md` 所在目录的绝对路径：

```bash
SKILL_DIR="/你的绝对路径/serverchan-max"
KEY="${SERVERCHAN_SENDKEY:-}"
if [ -z "$KEY" ] && [ -f "$SKILL_DIR/.env" ]; then
  KEY="$(sed -n 's/^export //; s/^SERVERCHAN_SENDKEY=//p' "$SKILL_DIR/.env" | tail -1 | tr -d "\"'\r ")"
fi
if printf '%s' "$KEY" | grep -qE '^scx-[0-9]+-'; then
  echo "OK uid=$(printf '%s' "$KEY" | sed -E 's/^scx-([0-9]+)-.*/\1/')"
else
  echo "MISSING"
fi
```

- 若输出 `OK uid=...`：直接跳到「发送消息」执行。
- 若输出 `MISSING`：
  1. 如果当前 Agent 有安全密钥请求工具（如 T3 / OpenCode 的 `request_secret`），**优先调用安全卡片**让用户私密输入 SendKey（`delivery: "file"`），随后用命令 `python3 -c ...` 将读取到的值写入 `<skill_dir>/.env`（内容为 `SERVERCHAN_SENDKEY=<key>\n`）并立即 `chmod 600`，同时删除临时文件；整个过程**绝不打印密钥明文**。
  2. 如果环境没有安全卡片工具，礼貌地请用户直接在终端执行下面一行写入（或提供 `.env` 内容让其自行创建），不要鼓励用户在聊天里明文发 Key：
     ```bash
     printf 'SERVERCHAN_SENDKEY=在此填入scx开头的完整密钥\n' > "$SKILL_DIR/.env" && chmod 600 "$SKILL_DIR/.env"
     ```
  3. 用户写好 `.env` 后，再重新运行一次上面的检查确认输出 `OK uid=...`，然后发送。

## 发送消息

请把 `SKILL_DIR` 替换为本 `SKILL.md` 所在目录的绝对路径（例如 `~/.agents/skills/serverchan-max`）：

### 1. 发送一条普通通知

```bash
python3 "$SKILL_DIR/scripts/scmax_notify.py" \
  --title "通知标题（不超过100字）" \
  --desp "**正文支持 GFM Markdown**

- 任务耗时：2m 15s
- 状态：全部通过" \
  --short "通知栏一句话摘要（不超过200字）" \
  --tag Velo --tag 开发通知
```

- 如需向接收方隐藏源站 IP（例如第三方/订阅推送场景），追加 `--noip`（对应 JSON `"noip": true`）。

### 2. 包装长命令：跑完自动合并成一条摘要推送（推荐）

跑编译、测试套件、批处理任务时优先用 `--run` 包装，**一次任务只发一条结果摘要**：

```bash
python3 "$SKILL_DIR/scripts/scmax_notify.py" \
  --run --tag 构建 --name "Linux cargo test" -- \
  cargo test --workspace --exclude velo-ui-gpui --exclude velo-app
```

- 命令的退出码会被保留（命令失败则脚本返回对应非零退出码，不会吞掉失败状态）。
- 推送内容自动包含：成功 ✅ / 失败 ❌、总耗时、退出码、输出末尾 25 行摘要（自动脱敏 `scx-` 字样）。

## 限流与降噪规则（脚本已内置强制执行，Agent 仍需配合降噪）

脚本代码层面已强制落实 SCMax 防火墙规则（按滚动 24h 总请求数计数，**不论成败**）：
- **本地预截断**：`title` ≤100 字、`short` ≤200 字、`desp` 按 UTF-8 字节截断在 32KB 以内、`tags` 去空去重且 ≤10 个，避免 `400 invalid_body` 白扣配额。
- **`400 / 401 / 403` 绝不重试**：直接返回失败与官方错误码。
- **`429` 严格遵循 `Retry-After` 头**：进入本地冷却期（状态存于用户本地 `~/.local/state/scmax-notify/state.json` 或 Windows `%LOCALAPPDATA%\scmax-notify\state.json`，**绝不包含密钥**）。**冷却期内的后续推送 0 次网络请求**，自动加入本地队列；冷却结束后的下一次触发会把队列**合并成一条摘要**一次补发。
- **`5xx` / 网络超时**：最多有限退避重试 2 次（间隔 2s → 5s）。
- **禁止重定向**：禁用 HTTP 自动重定向，防止 `Authorization` 头泄露。
- **Agent 侧降噪约定**：用户没有明确要求逐步汇报时，**不要把大任务拆成多条消息刷屏**——普通开发任务优先在结束时推送 1 条摘要，或仅在失败/需要人工决策时推送。

## 自检（离线，不消耗配额）

遇到脚本报错或用户想验证功能时运行（使用本地 mock server，不会发出真推送）：

```bash
python3 "$SKILL_DIR/scripts/scmax_notify.py" --self-test
```

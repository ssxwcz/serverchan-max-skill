---
name: serverchan-max
description: 通过 Server酱 Max（SCMax，max.ft07.com，SendKey 形如 scx-...）向用户手机推送消息通知。当用户要求「用 Server酱 通知我」「推送到我手机」「长任务/编译/测试完成后通知我」，或长耗时任务结束、批量任务完成、遇到失败/异常、需要用户拍板确认时使用。严格遵循 SCMax 新版 /v1/send 接口与 24h 防火墙限流、降噪合并、凭证安全规则。
---

# Server酱 Max（SCMax）手机推送通知

严格使用 Server酱 Max **新版接口**（`POST https://<uid>.max.ft07.com/v1/send`，`Authorization: Bearer` 头 + JSON Body），脚本位于本 skill 目录的 `scripts/scmax_notify.py`（Python 3 标准库零依赖）。

## 安全红线（必须遵守）

- **绝不硬编码、绝不 echo / print / log `SERVERCHAN_SENDKEY`**，绝不让密钥出现在命令行参数或输出文本中。
- **绝不把密钥写进 skill 安装目录**（例如 `~/.agents/skills/serverchan-max/.env` 或 `.claude/skills/.../.env`），否则 `npx skills update` 时会丢失或泄露。
- 密钥只写到**用户私有配置目录 `~/.config/serverchan-max/.env`**（默认全局），或**项目根目录 `.env`**（仅当用户明确要求按项目区分 SendKey 时使用，且必须先确保项目 `.gitignore` 忽略 `.env`）。

## 密钥读取优先级（脚本内置，从当前工作目录执行即可）

脚本按以下优先级自动解析 SendKey：
1. **进程环境变量 `SERVERCHAN_SENDKEY`**
2. **显式指定文件 `SCMAX_ENV_FILE`**（环境变量路径覆盖）
3. **项目级 `.env`**：从当前工作目录向上逐级查找最近的 `.env`，读取其中的 `SERVERCHAN_SENDKEY`（**绝不读取任何 `skills/` 目录树内的 `.env`**，即使当前目录恰好位于 skills 目录下也直接忽略）
4. **用户全局配置**：`~/.config/serverchan-max/.env`（Linux/macOS，遵循 `XDG_CONFIG_HOME`；Windows 为 `%APPDATA%\serverchan-max\.env`），读取时自动收紧权限为 `600`

## 首次检查与配置密钥（方案 A：缺 Key 时主动索取并落盘）

先运行一个无泄露检查确认密钥是否已配置（把 `<SKILL_DIR>` 替换为本 `SKILL.md` 所在目录的绝对路径）：

```bash
python3 "<SKILL_DIR>/scripts/scmax_notify.py" --title "自检" --self-test >/dev/null 2>&1
python3 -c '
import runpy, sys
ns = runpy.run_path("<SKILL_DIR>/scripts/scmax_notify.py", run_name="probe")
try:
    ns["resolve_sendkey"]()
    print("OK")
except ValueError as e:
    print("MISSING:", e)
'
```

- 若输出 `OK`：直接跳到「发送消息」执行。
- 若输出 `MISSING`：**主动向用户索取 SendKey 并落盘**（用户没有明确要求「只给当前项目用」时，默认写入用户全局配置 `~/.config/serverchan-max/.env`）：
  1. **优先使用安全密钥弹窗工具**（如 T3 / OpenCode 的 `request_secret`，`delivery: "file"`）让用户私密粘贴 `scx-...` 密钥。
  2. 收到托管临时文件路径后，用 Python 将其流式写入 `~/.config/serverchan-max/.env`（先 `mkdir -p` 并将目录设为 `700`），内容为 `SERVERCHAN_SENDKEY=<读取的key>\n`，并 `os.chmod(path, 0o600)`，然后删除该临时文件。**全程绝不打印或回显密钥**。
  3. 若当前环境没有安全弹窗工具，给出一条终端命令让用户自己执行写入（不要让用户在聊天里发明文 key）：
     ```bash
     mkdir -p ~/.config/serverchan-max && chmod 700 ~/.config/serverchan-max
     printf 'SERVERCHAN_SENDKEY=在此填入scx开头的完整密钥\n' > ~/.config/serverchan-max/.env
     chmod 600 ~/.config/serverchan-max/.env
     ```
- **若用户明确要求「只在当前项目生效 / 项目级配置」**：
  - 先确保项目根目录的 `.gitignore` 包含 `.env`（没有则先添加一行，若不存在 `.gitignore` 则创建）。
  - 然后把 `SERVERCHAN_SENDKEY=<key>` 写入**项目根目录 `.env`**（不要写进 skill 目录，也不要污染已有 `.env` 的其他键——若已有 `SERVERCHAN_SENDKEY=` 行则替换该行，没有则追加）。写入同样优先走安全弹窗临时文件流式写入，不落明文到命令行。

## 发送消息

把 `<SKILL_DIR>` 替换为本 `SKILL.md` 所在目录的绝对路径（例如 `~/.agents/skills/serverchan-max`）。

### 1. 发送一条普通通知

```bash
python3 "<SKILL_DIR>/scripts/scmax_notify.py" \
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
python3 "<SKILL_DIR>/scripts/scmax_notify.py" \
  --run --tag 构建 --name "Linux cargo test" -- \
  cargo test --workspace --exclude velo-ui-gpui --exclude velo-app
```

- 命令的退出码会被保留（命令失败则脚本返回对应非零退出码，不会吞掉失败状态）。
- 推送内容自动包含：成功 ✅ / 失败 ❌、总耗时、退出码、输出末尾 25 行摘要（自动脱敏 `scx-` 字样）。

## 限流与降噪规则（脚本内置强制约束 + Agent 配合）

- **本地预截断**：`title` ≤100 字、`short` ≤200 字、`desp` 按 UTF-8 字节截断在 32KB 以内、`tags` 去空去重且 ≤10 个，避免 `400 invalid_body` 白扣 24h 配额。
- **`400 / 401 / 403` 绝不重试**：直接返回失败与官方错误码。
- **`429` 严格遵循 `Retry-After` 头**：进入本地冷却期（状态存于 `~/.local/state/scmax-notify/state.json` 或 Windows `%LOCALAPPDATA%\scmax-notify\state.json`，不含密钥）。冷却期内 **0 次网络请求**，自动进本地队列；冷却结束后的下一次触发将队列**合并成一条摘要**一次补发。
- **`5xx` / 网络超时**：最多有限退避重试 2 次（2s → 5s）。
- **禁止重定向**：禁用 HTTP 自动重定向，防止 `Authorization` 头泄露。
- **Agent 侧降噪约定**：用户未明确要求逐步汇报时，不要把大任务拆成多条消息刷屏——优先在结束时推 1 条摘要，或仅在失败/需要人工决策时推送。

## 自检（离线，不消耗配额）

```bash
python3 "<SKILL_DIR>/scripts/scmax_notify.py" --self-test
```

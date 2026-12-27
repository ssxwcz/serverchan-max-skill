# serverchan-max-skill

一个面向 **Server酱 Max（SCMax，`max.ft07.com`）** 标准 Agent Skills 规范的手机推送技能，兼容 Claude Code、Codex、OpenCode 等所有支持 Agent Skills 的 AI Agent。

严格按照 SCMax 官方推荐的新版接口与防火墙规则实现：
- `POST https://<uid>.max.ft07.com/v1/send`，请求头 `Authorization: Bearer <SendKey>`，JSON Body。
- 本地预截断字段防止触发 `400 invalid_body` 白白消耗 24h 防火墙配额。
- `400 / 401 / 403` 绝不重试；`429` 严格按 `Retry-After` 进入本地冷却，冷却期内 **0 次网络请求**直接合并进队列，冷却结束后自动合并为一条摘要补发；`5xx` 有限退避重试最多 2 次。
- **密钥与 Skill 目录彻底分离**：密钥从不存放在 Skill 安装目录中，`npx skills update` 或重装绝不会丢 Key 或泄露 Key。

## 安装

使用 [`skills`](https://www.npmjs.com/package/skills) CLI 安装（`npx skills add` 本身不支持安装时交互输入密钥，本技能采用「首次使用时由 Agent 通过安全弹窗索取并落盘到用户配置目录」的标准方案）：

```bash
# 全局安装（推荐，所有项目可用）
npx skills add ssxwcz/serverchan-max-skill -g

# 或安装到当前项目
npx skills add ssxwcz/serverchan-max-skill
```

## 密钥配置与读取优先级

脚本按以下优先级读取 `SERVERCHAN_SENDKEY`：

1. **进程环境变量 `SERVERCHAN_SENDKEY`**
2. **环境变量 `SCMAX_ENV_FILE` 指定的 `.env` 文件**（路径覆盖）
3. **项目级 `.env`**：从当前工作目录向上逐级查找最近的 `.env`，使用其中的 `SERVERCHAN_SENDKEY`
   - 适合「每个项目用各自独立的 SendKey 区分推送来源」的场景。
4. **用户全局配置**：
   - Linux / macOS：`~/.config/serverchan-max/.env`（遵循 `XDG_CONFIG_HOME`）
   - Windows：`%APPDATA%\serverchan-max\.env`
   - 目录权限 `700`、文件权限 `600`，这是你日常默认使用的全局 SendKey 存放处。

### 配置方式

- **方式 1（推荐）：直接让 Agent 帮你配**
  安装后说「用 Server酱 给我推一条测试消息」，如果还没配密钥，Agent 会弹出安全输入卡片（支持该工具的客户端）向你索取 SendKey，并自动写入 `~/.config/serverchan-max/.env`。
- **方式 2：手动创建用户全局 `.env`**

  Linux / macOS：
  ```bash
  mkdir -p ~/.config/serverchan-max && chmod 700 ~/.config/serverchan-max
  echo 'SERVERCHAN_SENDKEY=scx-<uid>-你的24位base62密钥' > ~/.config/serverchan-max/.env
  chmod 600 ~/.config/serverchan-max/.env
  ```
  Windows PowerShell：
  ```powershell
  New-Item -ItemType Directory -Force "$env:APPDATA\serverchan-max" | Out-Null
  Set-Content -Path "$env:APPDATA\serverchan-max\.env" -Value "SERVERCHAN_SENDKEY=scx-<uid>-你的24位base62密钥"
  ```
- **方式 3：某个项目单独用一把 Key**
  把 `SERVERCHAN_SENDKEY=scx-...` 写进该项目的 `.env`（并确保该项目 `.gitignore` 忽略 `.env`），在该项目目录下调用时会自动优先使用它。

## 手动调用脚本

```bash
# 直接发消息
python3 scripts/scmax_notify.py --title "标题" --desp "**Markdown 正文**" --tag 标签

# 包装一条命令，执行完毕后自动合并成一条摘要推送（含耗时、退出码与末尾 25 行输出）
python3 scripts/scmax_notify.py --run --tag 构建 --name "构建测试" -- cargo build

# 运行离线自包含单元测试（使用本地 127.0.0.1 mock HTTP 服务，不消耗真实配额）
python3 scripts/scmax_notify.py --self-test
```

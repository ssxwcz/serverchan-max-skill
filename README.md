# serverchan-max-skill

一个面向 **Server酱 Max（SCMax，`max.ft07.com`）** 标准 Agent Skills 规范的手机推送技能，兼容 Claude Code、Codex、OpenCode 等所有支持 Agent Skills 的 AI Agent。

严格按照 SCMax 官方推荐的新版接口与防火墙规则实现：
- `POST https://<uid>.max.ft07.com/v1/send`，请求头 `Authorization: Bearer <SendKey>`，JSON Body。
- 本地预截断字段防止触发 `400 invalid_body` 白白消耗 24h 防火墙配额。
- `400 / 401 / 403` 绝不重试；`429` 严格按 `Retry-After` 进入本地冷却，冷却期内 **0 次网络请求**直接合并进队列，冷却结束后自动合并为一条摘要补发；`5xx` 有限退避重试最多 2 次。
- 密钥只从环境变量 `SERVERCHAN_SENDKEY` 或本 skill 根目录的 `.env` 读取，**绝不硬编码、绝不打印到日志、绝不提交进 Git**。

## 安装

使用 [`skills`](https://www.npmjs.com/package/skills) CLI 安装（`npx skills add` 原生不支持安装时交互输入密钥，本技能采用「首次使用自动向用户索取并落盘 `.env`」的标准方案）：

```bash
# 全局安装（推荐，所有项目可用）
npx skills add ssxwcz/serverchan-max-skill -g -y

# 或安装到当前项目
npx skills add ssxwcz/serverchan-max-skill -y
```

## 配置密钥（三选一，推荐第 1 种）

### 方式 1：首次使用时让 AI Agent 自动帮你配（零手动）

安装后直接对 Agent 说：
> 用 Server酱 给我推送一条测试消息，测试 title=「测试」

Skill 检测到尚未配置密钥时，会主动向你索取 `scx-...` 密钥，并自动写入到该 skill 根目录的 `.env`（Linux/macOS 权限自动设为 `600`）。`.env` 已在 `.gitignore` 中，永远不会被提交。

### 方式 2：手动创建 `.env`

在 skill 目录下新建 `.env` 文件（可复制 `.env.example`）：

```dotenv
SERVERCHAN_SENDKEY=scx-<uid>-你的24位base62密钥
```

### 方式 3：环境变量

在运行 Agent 的环境中设置（优先级高于 `.env`）：

```bash
export SERVERCHAN_SENDKEY="scx-<uid>-你的24位base62密钥"
```

## 手动调用脚本

```bash
# 直接发消息
python3 scripts/scmax_notify.py --title "标题" --desp "**Markdown 正文**" --tag 标签

# 包装一条命令，执行完毕后自动合并成一条摘要推送（含耗时、退出码与末尾 25 行输出）
python3 scripts/scmax_notify.py --run --tag 构建 --name "构建测试" -- cargo build

# 运行离线自包含单元测试（使用本地 127.0.0.1 mock HTTP 服务，不消耗真实配额）
python3 scripts/scmax_notify.py --self-test
```

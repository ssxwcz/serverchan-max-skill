---
name: serverchan-max
description: 通过 Server酱 Max（SCMax）向用户手机推送通知。当用户说「Server酱推送」「通知我手机」，或要求长任务完成、编译测试结束后发通知时使用。
---

# Server酱 Max 推送

脚本：`<SKILL_DIR>/scripts/scmax_notify.py`（`<SKILL_DIR>` 为本 `SKILL.md` 所在目录的绝对路径）。

## 发送

```bash
# 发消息（可选参数：--short 摘要、--tag 标签可重复、--noip 隐藏来源IP）
python3 "<SKILL_DIR>/scripts/scmax_notify.py" --title "标题" --desp "**Markdown 正文**" --tag 标签

# 包装命令：跑完自动推一条结果摘要（含耗时、退出码、末尾 25 行输出）
python3 "<SKILL_DIR>/scripts/scmax_notify.py" --run --name "任务名" --tag 标签 -- <命令...>
```

- 一次任务最多推一条摘要；仅成功完成、失败或需要用户确认时推送，不要逐步刷屏。
- `--run` 会保留被包装命令的退出码。

## 密钥规则

密钥读取顺序（脚本自动处理）：环境变量 `SERVERCHAN_SENDKEY` → 项目目录 `.env`（不读 skills 目录）→ 用户全局 `~/.config/serverchan-max/.env`（Windows 为 `%APPDATA%\serverchan-max\.env`）。

1. 发送前先跑检查（输出 `OK` 表示已就绪）：
   ```bash
   python3 "<SKILL_DIR>/scripts/scmax_notify.py" --check
   ```
2. 若输出 `MISSING`，写入 **`~/.config/serverchan-max/.env`**（仅当用户明确要求「只给当前项目用」时，才写项目根目录 `.env` 并确保项目 `.gitignore` 忽略它）：
   - **绝不写入 skill 目录下的 `.env`**。
   - **优先调用 `request_secret` 安全弹窗**（`delivery: "file"`）让用户填 SendKey，再用 Python 将临时文件内容流式写入目标文件（格式 `SERVERCHAN_SENDKEY=<key>\n`，目录 `chmod 700`、文件 `chmod 600`）并删除临时文件，全程不打印密钥。
   - 无弹窗工具时，让用户在终端自行执行：
     ```bash
     mkdir -p -m 700 ~/.config/serverchan-max && printf 'SERVERCHAN_SENDKEY=在此填入scx-密钥\n' > ~/.config/serverchan-max/.env && chmod 600 ~/.config/serverchan-max/.env
     ```

#!/usr/bin/env python3
"""SCMax (Server酱 Max) push notification helper for Agent Skills.

Usage:
  python3 scripts/scmax_notify.py --title "标题" --desp "Markdown" [--short "摘要"] [--tag 标签] [--noip]
  python3 scripts/scmax_notify.py --run [--tag 标签] [--name 任务名] -- <命令...>
  python3 scripts/scmax_notify.py --self-test

Security invariants:
  - Reads SendKey from env / project .env / user config .env (never hardcoded, never logged).
  - Never follows HTTP redirects (prevents Authorization header leakage).
  - Never writes the SendKey to state/cache files (state file stores only timestamps/counts/queued text).
  - Skill directory NEVER stores secrets (safe to reinstall/update via `npx skills update`).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

SENDKEY_ENV = "SERVERCHAN_SENDKEY"
ENV_FILE_OVERRIDE_ENV = "SCMAX_ENV_FILE"

IS_WINDOWS = os.name == "nt"
if IS_WINDOWS:
    STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "scmax-notify"
else:
    STATE_DIR = Path(os.environ.get("SCMAX_NOTIFY_STATE_DIR", str(Path.home() / ".local" / "state" / "scmax-notify")))
STATE_FILE = STATE_DIR / "state.json"


def global_env_file() -> Path:
    """User-level config location (~/.config/serverchan-max/.env on Linux/macOS; %APPDATA% on Windows)."""
    if IS_WINDOWS:
        base = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "serverchan-max" / ".env"

MAX_TITLE_CHARS = 100
MAX_SHORT_CHARS = 200
MAX_DESP_BYTES = 32 * 1024  # 32768 bytes hard limit on server; we truncate slightly below to avoid 400 invalid_body
SAFE_DESP_BYTES = MAX_DESP_BYTES - 128
MAX_TAGS = 10
MAX_TAG_CHARS = 32

DEFAULT_TIMEOUT_SECONDS = 10
MAX_5XX_RETRIES = 2

UID_RE = re.compile(r"^scx-(\d+)-")


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


@dataclass
class SendResult:
    ok: bool
    status: int
    message_id: str = ""
    detail: str = ""
    queued: bool = False


def _load_state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_FILE)
    os.chmod(STATE_FILE, 0o600)


def _read_key_from_env_file(path: Path, tighten_permissions: bool = False) -> str:
    try:
        if tighten_permissions and os.name != "nt":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == SENDKEY_ENV:
                v = v.strip()
                if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                    v = v[1:-1]
                return v.strip()
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        return ""
    return ""


def _is_inside_skills_dir(directory: Path) -> bool:
    """Return True if directory sits inside any '.agents/skills', '.claude/skills', 'skills', etc."""
    parts = directory.parts
    return "skills" in parts


def find_project_env_file(start: Path | None = None) -> Path | None:
    """Walk upward from cwd to find the nearest project .env containing SERVERCHAN_SENDKEY.

    NEVER reads .env inside any skills directory (neither directly nor via parent traversal).
    """
    cur = (start or Path.cwd()).resolve()
    if _is_inside_skills_dir(cur):
        return None
    for directory in [cur, *cur.parents]:
        candidate = directory / ".env"
        if candidate.is_file() and _read_key_from_env_file(candidate):
            return candidate
    return None


def resolve_sendkey() -> str:
    # 1. Process environment variable
    key = os.environ.get(SENDKEY_ENV, "").strip()
    if key:
        if not UID_RE.match(key):
            raise ValueError(f"环境变量 {SENDKEY_ENV} 格式不合法，应为 scx-<uid>-<24位base62>")
        return key

    # 2. Explicit override via SCMAX_ENV_FILE
    override = os.environ.get(ENV_FILE_OVERRIDE_ENV, "").strip()
    if override:
        p = Path(override).expanduser()
        key = _read_key_from_env_file(p, tighten_permissions=False)
        if key and UID_RE.match(key):
            return key

    # 3. Project-level nearest .env (walking up from cwd)
    proj_env = find_project_env_file()
    if proj_env is not None:
        key = _read_key_from_env_file(proj_env, tighten_permissions=False)
        if key:
            if not UID_RE.match(key):
                raise ValueError(f"项目级 {proj_env} 中的 {SENDKEY_ENV} 格式不合法")
            return key

    # 4. User-level global config ~/.config/serverchan-max/.env (safe from npx skills update)
    g_env = global_env_file()
    key = _read_key_from_env_file(g_env, tighten_permissions=True)
    if key:
        if not UID_RE.match(key):
            raise ValueError(f"全局配置 {g_env} 中的 {SENDKEY_ENV} 格式不合法")
        return key

    raise ValueError(
        "未找到有效的 Server酱 Max SendKey。请设置环境变量 SERVERCHAN_SENDKEY，"
        "或在项目 .env 中配置，或写入用户全局配置 ~/.config/serverchan-max/.env"
    )


def endpoint_for(key: str) -> str:
    m = UID_RE.match(key)
    assert m is not None
    return f"https://{m.group(1)}.max.ft07.com/v1/send"


def truncate_chars(text: str, max_chars: int) -> str:
    text = text or ""
    return text if len(text) <= max_chars else text[: max_chars - 1] + "…"


def truncate_desp_utf8(text: str, max_bytes: int = SAFE_DESP_BYTES) -> str:
    raw = (text or "").encode("utf-8")
    if len(raw) <= max_bytes:
        return text or ""
    suffix = "\n\n…（正文超过 32KB，已截断）".encode("utf-8")
    budget = max(0, max_bytes - len(suffix))
    head = raw[:budget].decode("utf-8", errors="ignore")
    return head + suffix.decode("utf-8")


def sanitize_tags(tags: list[str] | None) -> list[str]:
    out: list[str] = []
    for t in tags or []:
        cleaned = (t or "").strip()
        if not cleaned:
            continue
        cleaned = truncate_chars(cleaned, MAX_TAG_CHARS)
        if cleaned not in out:
            out.append(cleaned)
        if len(out) >= MAX_TAGS:
            break
    return out


def build_payload(
    title: str,
    desp: str = "",
    short: str = "",
    tags: list[str] | None = None,
    noip: bool = False,
) -> dict:
    t = truncate_chars((title or "").strip(), MAX_TITLE_CHARS)
    if not t:
        t = "Velo 开发通知"
    body: dict = {"title": t}
    d = truncate_desp_utf8(desp) if desp else ""
    if d:
        body["desp"] = d
    s = truncate_chars(short.strip(), MAX_SHORT_CHARS) if short else ""
    if s:
        body["short"] = s
    clean_tags = sanitize_tags(tags)
    if clean_tags:
        body["tags"] = clean_tags
    if noip:
        body["noip"] = True
    return body


def parse_retry_after(raw: str | None, default: int = 60) -> int:
    if not raw:
        return default
    raw = raw.strip()
    if raw.isdigit():
        return max(1, int(raw))
    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(raw)
        delta = int(dt.timestamp() - time.time())
        return max(1, delta)
    except Exception:
        return default


def _sanitize_err_detail(raw: str) -> str:
    """Extract only safe official error code/message fields; never echo request data."""
    if not raw:
        return "空响应体"
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            parts = [str(obj[k]) for k in ("code", "error", "scope", "message") if k in obj and obj[k]]
            if parts:
                return "; ".join(parts)[:200]
    except Exception:
        pass
    # Fallback: strip any potential scx- keys from arbitrary upstream text
    cleaned = re.sub(r"scx-\d+-[A-Za-z0-9]+", "<redacted>", raw)
    return cleaned.strip()[:200]


def _post_once(url: str, key: str, payload: dict, timeout: int = DEFAULT_TIMEOUT_SECONDS):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
    )
    opener = urllib.request.build_opener(NoRedirectHandler)
    return opener.open(req, timeout=timeout)


def flush_queue(key: str, state: dict, now: float) -> None:
    """If cooldown has passed, merge queued messages into ONE summary push."""
    queue = state.get("queue") or []
    cooldown_until = float(state.get("cooldown_until") or 0)
    if not queue or now < cooldown_until:
        return
    if len(queue) == 1:
        merged = queue[0]
    else:
        lines = [f"合并补发 {len(queue)} 条冷却期积压通知："]
        for idx, item in enumerate(queue[:15], 1):
            title = item.get("title", "通知")
            desp = (item.get("desp") or "").strip().splitlines()
            summary = desp[0][:120] if desp else ""
            lines.append(f"{idx}. **{title}**" + (f" — {summary}" if summary else ""))
        if len(queue) > 15:
            lines.append(f"… 其余 {len(queue) - 15} 条略去")
        merged = build_payload(
            title=f"合并摘要（{len(queue)} 条）",
            desp="\n\n".join(lines),
            short=f"冷却结束后合并补发 {len(queue)} 条通知",
            tags=[t for q in queue for t in (q.get("tags") or [])],
            noip=any(q.get("noip") for q in queue),
        )
    res = _send_direct(key, merged, state)
    if res.ok:
        state["queue"] = []
        _save_state(state)


def _send_direct(key: str, payload: dict, state: dict) -> SendResult:
    url = endpoint_for(key)
    attempt_5xx = 0
    backoffs = [2, 5]

    while True:
        try:
            with _post_once(url, key, payload) as resp:
                status = resp.getcode()
                raw = resp.read(65536).decode("utf-8", errors="replace")
                if status == 200:
                    mid = ""
                    try:
                        mid = str(json.loads(raw).get("message_id") or json.loads(raw).get("pushid") or "")
                    except Exception:
                        pass
                    state["last_sent_at"] = time.time()
                    state["cooldown_until"] = 0
                    _save_state(state)
                    return SendResult(ok=True, status=200, message_id=mid)
        except urllib.error.HTTPError as e:
            status = e.code
            raw = e.read(65536).decode("utf-8", errors="replace")
            if status in (400, 401, 403):
                detail = _sanitize_err_detail(raw)
                return SendResult(ok=False, status=status, detail=f"HTTP {status}（不重试）: {detail}")
            if status == 429:
                retry_after = parse_retry_after(e.headers.get("Retry-After"))
                state["cooldown_until"] = time.time() + retry_after
                _save_state(state)
                return SendResult(
                    ok=False,
                    status=429,
                    detail=f"HTTP 429 触发限流，已按 Retry-After={retry_after}s 记录冷却期，本条转入合并队列",
                )
            if 500 <= status < 600:
                attempt_5xx += 1
                if attempt_5xx > MAX_5XX_RETRIES:
                    return SendResult(ok=False, status=status, detail=f"HTTP {status} 服务端错误，已达最大重试次数 {MAX_5XX_RETRIES}")
                time.sleep(backoffs[min(attempt_5xx - 1, len(backoffs) - 1)])
                continue
            # 3xx (redirects disabled) or other unexpected codes: do not retry blindly
            return SendResult(ok=False, status=status, detail=f"HTTP {status} 非预期响应，未重试")
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            attempt_5xx += 1
            if attempt_5xx > MAX_5XX_RETRIES:
                return SendResult(ok=False, status=0, detail=f"网络超时/连接失败，已达最大重试次数 {MAX_5XX_RETRIES}")
            time.sleep(backoffs[min(attempt_5xx - 1, len(backoffs) - 1)])


def send_notification(
    title: str,
    desp: str = "",
    short: str = "",
    tags: list[str] | None = None,
    noip: bool = False,
) -> SendResult:
    key = resolve_sendkey()
    payload = build_payload(title=title, desp=desp, short=short, tags=tags, noip=noip)
    state = _load_state()
    now = time.time()

    # If currently inside a 429 cooldown, queue immediately without sending (0 wasted firewall requests)
    if float(state.get("cooldown_until") or 0) > now:
        state.setdefault("queue", []).append(payload)
        _save_state(state)
        remain = int(float(state["cooldown_until"]) - now)
        return SendResult(
            ok=False,
            status=429,
            queued=True,
            detail=f"处于 429 冷却期（剩余 {remain}s），消息已合并进本地队列（{len(state['queue'])} 条），冷却结束后自动合并补发",
        )

    # Cooldown expired: flush previously queued items first if present
    if state.get("queue"):
        flush_queue(key, state, now)
        if float(state.get("cooldown_until") or 0) > time.time():
            state.setdefault("queue", []).append(payload)
            _save_state(state)
            return SendResult(ok=False, status=429, queued=True, detail="补发时再次触发 429，本条已并入队列继续等待冷却")

    res = _send_direct(key, payload, state)
    if res.status == 429:
        # Re-queue this message so it merges with anything else in cooldown
        st = _load_state()
        st.setdefault("queue", []).append(payload)
        _save_state(st)
        res.queued = True
    return res


def redact_text(text: str) -> str:
    text = re.sub(r"scx-\d+-[A-Za-z0-9]+", "<redacted>", text)
    return text


def run_and_notify(args: argparse.Namespace) -> int:
    cmd = args.cmd
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("--run 模式需要在 -- 后提供要执行的命令", file=sys.stderr)
        return 2

    name = args.name or os.path.basename(cmd[0])
    tags = list(args.tag or []) + ["开发通知"]
    started = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    elapsed = time.time() - started

    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    combined = redact_text(combined)
    lines = [ln for ln in combined.splitlines() if ln.strip()]
    tail = "\n".join(lines[-25:]) if lines else "（无输出）"

    if proc.returncode == 0:
        title = f"✅ {name} 完成（{elapsed:.1f}s）"
        desp = f"**任务**：`{redact_text(' '.join(cmd))}`\n\n- 耗时：{elapsed:.1f}s\n- 退出码：0\n\n**末尾输出摘要**：\n```\n{tail}\n```"
        short = f"{name} 成功，耗时 {elapsed:.1f}s"
    else:
        title = f"❌ {name} 失败（退出码 {proc.returncode}）"
        desp = f"**任务**：`{redact_text(' '.join(cmd))}`\n\n- 耗时：{elapsed:.1f}s\n- 退出码：{proc.returncode}\n\n**末尾输出摘要**：\n```\n{tail}\n```"
        short = f"{name} 失败（退出码 {proc.returncode}）"

    try:
        res = send_notification(title=title, desp=desp, short=short, tags=tags, noip=args.noip)
        if res.ok:
            print(f"[velo-dev-notify] 推送成功 message_id={res.message_id}")
        else:
            print(f"[velo-dev-notify] 推送未即时送达（已自动处理降噪/队列）: {res.detail}", file=sys.stderr)
    except ValueError as e:
        print(f"[velo-dev-notify] 推送跳过: {e}", file=sys.stderr)

    # Forward child's output streams for normal terminal visibility
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    return proc.returncode


def self_test() -> int:
    import http.server
    import socketserver
    import tempfile
    import threading

    global STATE_DIR, STATE_FILE

    failures: list[str] = []

    def check(cond: bool, name: str) -> None:
        print(("  PASS " if cond else "  FAIL ") + name)
        if not cond:
            failures.append(name)

    fake_key = "scx-99999-" + "A" * 24
    check(endpoint_for(fake_key) == "https://99999.max.ft07.com/v1/send", "uid regex resolves exact endpoint")
    try:
        resolve_sendkey_bad = "bad-key"
        m = UID_RE.match(resolve_sendkey_bad)
        check(m is None, "invalid SendKey rejected by regex")
    except Exception:
        check(False, "invalid SendKey rejected by regex")

    p = build_payload("  " + "长" * 200, "正文" * 20000, "短" * 300, ["", " 生产 ", "生产", "b"] + [f"t{i}" for i in range(20)], noip=True)
    check(len(p["title"]) == MAX_TITLE_CHARS, "title truncated to 100 chars")
    check(len(p["short"]) == MAX_SHORT_CHARS, "short truncated to 200 chars")
    check(len(p["desp"].encode("utf-8")) <= MAX_DESP_BYTES, "desp truncated under 32KB UTF-8 safe")
    check(len(p["tags"]) == 10 and p["tags"][0] == "生产" and p["tags"].count("生产") == 1, "tags dedup + max 10 + trim")
    check(p["noip"] is True, "noip flag included")

    requests_log: list[dict] = []
    responses_queue: list[tuple[int, dict, str]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8")
            requests_log.append({
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "body": json.loads(body),
            })
            status, headers, resp_body = responses_queue.pop(0)
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(resp_body.encode("utf-8"))))
            self.end_headers()
            self.wfile.write(resp_body.encode("utf-8"))

        def log_message(self, fmt, *args):  # silence test logs
            pass

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as httpd, tempfile.TemporaryDirectory() as tmp:
        port = httpd.server_address[1]
        orig_endpoint_for = endpoint_for
        globals()["endpoint_for"] = lambda key: f"http://127.0.0.1:{port}/v1/send"
        STATE_DIR = Path(tmp) / "state"
        STATE_FILE = STATE_DIR / "state.json"

        server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        server_thread.start()

        os.environ[SENDKEY_ENV] = fake_key
        real_sleep = time.sleep
        time.sleep = lambda s: None  # speed up backoff sleeps in tests

        try:
            # 1. Success 200
            responses_queue.append((200, {}, '{"pushid":"1","message_id":"1"}'))
            r = send_notification("测试标题", "正文")
            check(r.ok and r.status == 200 and r.message_id == "1", "HTTP 200 returns message_id")
            check(requests_log[-1]["auth"] == f"Bearer {fake_key}", "Authorization Bearer header sent correctly")

            # 2. 400/401/403 never retry
            for code in (400, 401, 403):
                requests_log.clear()
                responses_queue.clear()
                for _ in range(3):
                    responses_queue.append((code, {}, '{"code":"invalid_key","message":"bad"}'))
                r = send_notification("测试", "正文")
                responses_queue.clear()
                check(len(requests_log) == 1 and r.status == code and not r.ok, f"HTTP {code} never retries (1 request)")

            # 3. 429 obeys Retry-After, enters cooldown, queues subsequent messages without network calls, then flushes merged
            requests_log.clear()
            responses_queue.clear()
            responses_queue.append((429, {"Retry-After": "120"}, '{"error":"too_many_requests","scope":"sendkey"}'))
            r1 = send_notification("第一条", "内容1")
            check(r1.status == 429 and r1.queued and len(requests_log) == 1, "HTTP 429 sets cooldown and queues item")
            # Second message during cooldown: should NOT make an HTTP request
            r2 = send_notification("第二条", "内容2")
            check(r2.queued and len(requests_log) == 1, "429 cooldown window sends ZERO extra network requests (protects 24h quota)")
            # Simulate cooldown expiry and flush queue on next send
            st = _load_state()
            st["cooldown_until"] = 0
            _save_state(st)
            responses_queue.append((200, {}, '{"message_id":"merged-1"}'))
            responses_queue.append((200, {}, '{"message_id":"next-1"}'))
            r3 = send_notification("第三条（冷却结束后新消息）", "内容3")
            check(r3.ok and len(requests_log) == 3, "after cooldown: 1 merged flush + 1 new request")
            check("合并摘要（2 条）" in requests_log[-2]["body"]["title"], "queued items merged into ONE summary")

            # 4. 5xx retries up to max (2 retries = 3 total attempts)
            requests_log.clear()
            responses_queue.clear()
            for _ in range(3):
                responses_queue.append((502, {}, "bad gateway"))
            r4 = send_notification("测试5xx", "")
            check(r4.status == 502 and not r4.ok and len(requests_log) == 3, "HTTP 502 retried exactly MAX_5XX_RETRIES (2) times")

            # 5. State file never contains the SendKey
            raw_state = STATE_FILE.read_text(encoding="utf-8")
            check(fake_key not in raw_state, "SendKey NEVER written into state file")

            # 6. Key resolution precedence: env > project .env (walking up) > global XDG .env
            global_orig_xdg = os.environ.get("XDG_CONFIG_HOME")
            orig_cwd = os.getcwd()
            with tempfile.TemporaryDirectory() as cfg_tmp, tempfile.TemporaryDirectory() as proj_tmp:
                try:
                    os.environ["XDG_CONFIG_HOME"] = str(Path(cfg_tmp) / "xdg")
                    os.environ.pop(SENDKEY_ENV, None)
                    os.environ.pop("SCMAX_ENV_FILE", None)
                    g_file = global_env_file()
                    g_file.parent.mkdir(parents=True, exist_ok=True)
                    g_key = "scx-11111-" + "B" * 24
                    g_file.write_text(f"SERVERCHAN_SENDKEY={g_key}\n", encoding="utf-8")

                    # Only global exists -> returns global
                    check(resolve_sendkey() == g_key, "Key fallback to global ~/.config/serverchan-max/.env")

                    # Project .env in parent dir overrides global for subdir cwd
                    sub = Path(proj_tmp) / "a" / "b"
                    sub.mkdir(parents=True)
                    os.chdir(sub)
                    p_key = "scx-22222-" + "C" * 24
                    (Path(proj_tmp) / ".env").write_text(f"SERVERCHAN_SENDKEY={p_key}\n", encoding="utf-8")
                    check(resolve_sendkey() == p_key, "Project .env (found via upward walk) overrides global .env")

                    # Process env overrides project .env
                    e_key = "scx-33333-" + "D" * 24
                    os.environ[SENDKEY_ENV] = e_key
                    check(resolve_sendkey() == e_key, "Process env SERVERCHAN_SENDKEY overrides project .env")
                    os.environ.pop(SENDKEY_ENV, None)

                    # NEVER read .env inside any skills directory even if cwd is inside it
                    skills_sub = Path(cfg_tmp) / "fake-skills" / "skills" / "serverchan-max"
                    skills_sub.mkdir(parents=True)
                    s_key = "scx-44444-" + "E" * 24
                    (Path(cfg_tmp) / "fake-skills" / "skills" / ".env").write_text(f"SERVERCHAN_SENDKEY={s_key}\n", encoding="utf-8")
                    os.chdir(skills_sub)
                    check(resolve_sendkey() == g_key, "Skills directory .env is NEVER read (falls back to global)")
                finally:
                    os.chdir(orig_cwd)
                    os.environ.pop(SENDKEY_ENV, None)
                    if global_orig_xdg is None:
                        os.environ.pop("XDG_CONFIG_HOME", None)
                    else:
                        os.environ["XDG_CONFIG_HOME"] = global_orig_xdg
        finally:
            time.sleep = real_sleep
            globals()["endpoint_for"] = orig_endpoint_for
            os.environ.pop(SENDKEY_ENV, None)
            httpd.shutdown()

    print(f"\nSelf-test: {'ALL PASSED' if not failures else f'{len(failures)} FAILED'}")
    return 0 if not failures else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="SCMax developer push helper")
    parser.add_argument("--title", help="通知标题（最多 100 字）")
    parser.add_argument("--desp", help="GFM Markdown 正文（最大 32KB）")
    parser.add_argument("--short", default="", help="通知栏摘要（最多 200 字）")
    parser.add_argument("--tag", action="append", default=[], help="标签（可重复，最多 10 个）")
    parser.add_argument("--noip", action="store_true", help="向接收方隐藏源站 IP")
    parser.add_argument("--run", action="store_true", help="执行一条命令并在完成后推送合并摘要")
    parser.add_argument("--name", help="--run 模式下的任务显示名")
    parser.add_argument("--self-test", action="store_true", help="运行离线单元测试（不访问真实服务器）")
    parser.add_argument("--check", action="store_true", help="检查密钥是否已配置（仅输出 OK 或 MISSING，不泄露密钥）")
    parser.add_argument("cmd", nargs=argparse.REMAINDER, help="-- 后的命令")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    if args.check:
        try:
            resolve_sendkey()
            print("OK")
            return 0
        except ValueError:
            print("MISSING")
            return 1

    if args.run:
        return run_and_notify(args)

    if not args.title and not args.desp:
        print("请提供 --title 或 --desp，或使用 --run 包装命令", file=sys.stderr)
        return 2

    try:
        res = send_notification(title=args.title or "Velo 通知", desp=args.desp or "", short=args.short, tags=args.tag, noip=args.noip)
    except ValueError as e:
        print(f"配置错误: {e}", file=sys.stderr)
        return 2

    if res.ok:
        print(f"推送成功 (message_id={res.message_id})")
        return 0
    print(f"推送结果: {res.detail}", file=sys.stderr)
    return 1 if not res.queued else 0


if __name__ == "__main__":
    sys.exit(main())

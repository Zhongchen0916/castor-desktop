# Castor 双子星

**Two AIs. One conversation.** · Windows · Experimental source preview · Apache-2.0

Start with Claude Code, continue with Codex, or switch back in the same desktop window. Castor links local chat histories and selects context for the next turn. Each provider keeps its own account, tools and limits.

在同一个窗口里切换 Claude 套餐、Claude API 和 Codex。通过本地会话关联、近期消息和早期摘录衔接任务。当前为中文界面的 Windows 源码预览版，尚未发布安装包。

> **Use a disposable Windows profile with synthetic data.** Sync can rewrite both clients’ files, indexes and settings. Chats can cross personal and workplace accounts. Model calls may transmit context, attachments and tool results and incur charges. Only share data you are authorized to share.

> **请在独立 Windows 测试账户中使用虚构数据。** 同步会改写原生文件，可能跨个人和公司账号复制聊天。请先备份两个客户端的数据，确保有权共享。模型调用可能上传上下文和文件并产生费用。请勿以管理员身份运行。

## Offline demo / 离线测试

Run `python -m unittest -v test_context` from this folder. The tests use synthetic messages and an in-memory database. No login or provider request is required.

## Run from source / 从源码启动

Use Windows 10/11 x64, Python 3.9+ with venv, Edge WebView2 and the two desktop clients. Sign in to both CLIs independently and create a sample chat in each. Castor expects the default user folders and discoverable CLI executables. In PowerShell at the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
# Only after reading the warnings above, in a test profile
$env:CASTOR_ENABLE_NATIVE_SYNC = '1'
.\.venv\Scripts\python.exe Castor.py
```

Without the switch the launcher exits before reading chats. Source mode runs the foreground UI. To build the tray app locally, install PyInstaller in the venv and run `.\.venv\Scripts\python.exe -m PyInstaller Castor.spec`. Start it from the same opted-in shell. No vendor CLI or browser extension is bundled.

## How it works / 工作原理

| Area | Implementation |
| --- | --- |
| Window and routing | `Castor.py`, `ui.html` and `engine.py` select CLI, billing route and model. Work and Engineering prefer Codex. Daily and Travel prefer Claude. |
| History | `bridge.py` and `native_sync.py` read local records. SQLite stores links and preferences under `~/.codex/shared-chat.sqlite`. |
| Continuity | `handoff.py`, `mirror_text.py` and `tri_sync.py` reconcile linked messages and metadata. `compact_guard.py` handles long histories. |
| Context | The transfer function skips raw tool arrays, keeps recent dialogue and ranks excerpts against the next question. Budgets are approximate and details can be lost. |

## Limits and safety / 限制

- Back up `~/.claude`, `~/.codex` and Claude desktop data under LocalAppData. Close all clients before restoring. Only use trusted local caches.
- Linked permanent deletion is off by default. The separate experimental option `CASTOR_LINKED_DELETE=1` can propagate earlier deletion markers. Leave it unset with real data.
- Local formats vary by client version. Updates can break pairing, compaction, billing display and tool support. This independent project is unaffiliated with the vendors.
- 仅支持部分本地记录。分组提醒不能隔离账号。模型记忆、权限、工具、附件和上下文上限可能不同。用量与赠额请以服务商账单为准。
- Use synthetic examples in issues. Never publish logs, credentials or real chat data.

[Apache-2.0](LICENSE) covers this source. Third-party dependencies retain their respective licenses.

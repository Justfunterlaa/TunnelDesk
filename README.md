# TunnelDesk

Windows SSH 反向隧道桌面工具 —— 让远程 Linux 服务器通过本机 Clash 代理上网（支持 `~/.ssh/config` 别名、自动检测本机代理、一键释放端口占用、Bash/Zsh 智能持久配置与系统托盘常驻）。

![TunnelDesk](TunnelDesk.png)

## 下载使用

前往 [Releases 最新版本](https://github.com/Justfunterlaa/TunnelDesk/releases/latest) 下载 `TunnelDesk.exe`，双击即可启动。Windows 需安装 OpenSSH 客户端，无需另外安装 Python。

## 赞助推荐

- **Taomu 海外API中转站**：[taomu.xyz](https://taomu.xyz)
- **Taomu 视频生成网站**：[aivideo.taomu.xyz](https://aivideo.taomu.xyz)

---

## 快速使用（让服务器通过本地 Clash 上网）

1. **选择或填写服务器**：
   - 支持直接从下拉列表选择 `~/.ssh/config` 中的 SSH 别名（支持包含下划线 `_` 的别名，如 `gpu_01`），或手动输入服务器 IP / 域名。
   - **SSH 用户与端口均可选填**：留空时自动沿用 `~/.ssh/config` 的 `User`、`Port`、`ProxyJump` 与密钥配置；界面下方会实时显示 `ssh -G` 解析出的实际连接目标。
2. **确认本机 Clash 端口**：
   - 点「检测」按钮可自动识别 Windows 系统代理及常见本机端口（如 `7890`、`7897`、`7891`、`10808` 等）。
   - Clash 混合端口（Mixed）建议保持默认的 `HTTP / Mixed` 模式；`SOCKS5` 模式部分命令行工具（如未装 PySocks 的 `pip`、`npm`、`apt`、`conda`）不支持。
3. **建立隧道与释放占用**：
   - 服务器首选代理端口默认 `1081`（可用 `-1` / `+1` 微调）。默认**不会**自动顺延端口（如需要可自行勾选「占用时顺延 1082–1086」）。
   - 如果首选端口（如 `1081`）被本机残留 `ssh.exe` 或服务器僵尸 `sshd` 占用，可点击端口旁的「**释放占用**」一键清理，再建立或切回 `1081`。若端口被非 `sshd` 进程占用，软件会弹窗确认后再强制结束。
   - 点「建立隧道」，等待右上角状态变绿且右侧显示「SSH 已确认」。
4. **在服务器终端启用代理**：
   - 点「复制当前终端命令」，在服务器终端中粘贴并回车。
   - 命令自动包含 `no_proxy=localhost,127.0.0.1,::1`（避免服务器本地服务如 vLLM / Ollama / Jupyter 流量被误发回本机 Clash），并在切换 HTTP / SOCKS5 时清理对侧残留环境变量。
   - 点「复制测试命令」可一键验证服务器 → 隧道 → Clash → 外网整条链路是否畅通；点「复制关闭代理」可立即清除当前终端代理变量。

## 智能持久配置（支持 Bash & Zsh，可选）

点「复制 Bash / Zsh 持久配置」并在服务器终端执行（点击复制本身不会修改服务器）：

- 会在 `~/.tunneldesk-proxy.sh` 写入按需检测脚本，并在 `~/.bashrc`（若存在 `~/.zshrc` 也会同步）末尾追加一行 `# TunnelDesk` 加载项。
- **不会造成断网残留**：新开终端时，脚本会先检测 `127.0.0.1:<端口>` 是否正在监听——**只有隧道在线时才自动启用代理**；关掉 TunnelDesk 后新终端保持直连，不会出现 `Connection refused`。
- 内置快捷命令 `td_proxy_on` 与 `td_proxy_off`，可在任意终端随时手动开关代理。
- 如需彻底移除，直接点「复制卸载」并在服务器执行即可清理配置并取消当前终端代理。

## 断线重连、排障与托盘常驻

- **智能重连与自动清理僵尸端口**：后台连接默认传入 `-o ConnectionAttempts=1`，区分「TCP 连接超时/拒绝/不可达」、「SSH 握手或认证超时」与「等待服务器确认转发超时」。OpenSSH 心跳 15 秒 × 3 次超时；网络瞬断或短暂 DNS 不可用时按 1、2、4、8、16、30 秒退避自动重连。无论断线重连还是手动重连，若首选端口（如 `1081`）因本机残留 `ssh.exe` 或远端僵尸 `sshd` 被占用导致转发失败，程序会自动安全清理残留 SSH 连接并立即重连原端口（最多 2 次），且绝不自动结束非 `sshd` 进程。
- **免密与密码登录**：后台隧道默认使用本机 OpenSSH 免密公钥或 `ssh-agent`。如私钥设有口令，请先运行 `ssh-add` 解锁；如服务器仅支持密码登录，或需要手动排障，可随时点「复制 SSH 命令」（已自动移除 `BatchMode=yes` 与 `-v`），粘贴到 PowerShell 直接运行。
- **排障与崩溃日志**：在底部日志栏勾选「详细 SSH 日志」可查看完整 OpenSSH `debug1` 调试输出，支持一键复制或清空；点击右下角 Clash 状态文字可立即手动复测。如遇意外异常退出，堆栈会自动写入 `%APPDATA%\TunnelDesk\crash.log` 并弹窗提示。
- **系统托盘与防误关**：点右上角「最小化到托盘」可将程序收起到系统托盘后台常驻，托盘图标角标随在线/重连/异常状态变色，右键可快速复制命令、开关隧道或退出。隧道运行时点右上角 `×` 会二次确认，防止手滑误断。
- **多服务器预设**：左上角可新建、切换或删除多组服务器预设，配置保存在 `%APPDATA%\TunnelDesk\settings.json`。

## 从源码运行与打包

- **源码运行**（需带 Tkinter 的 Python 3.10+）：
  ```powershell
  python TunnelDesk.py
  ```
- **打包为单文件 / 目录版 EXE**（需安装 `pyinstaller`，建议加 `--noupx` 避免安全软件误报或临时解压拦截）：
  ```powershell
  pyinstaller --noconfirm --clean --onefile --windowed --noupx --name TunnelDesk TunnelDesk.py
  ```

## 注意事项

- **Clash TUN / 全局模式**：若本机 Clash 开启了全局或 TUN 模式，建议将服务器 IP/域名加入直连（`DIRECT`）规则，避免 SSH 隧道自身流量经代理绕路导致延迟升高或断流。
- **多人共享服务器安全**：反向转发监听在服务器 `127.0.0.1:<端口>`，同台 Linux 服务器上的其他本地用户也可访问该回环端口；在公共/实验室服务器上请留意本机 Clash 的内网访问控制或认证设置。

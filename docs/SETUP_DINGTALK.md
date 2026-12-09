# 钉钉接入指南（官方 dws CLI 只读）

> **只读安全声明**：《禾杨情报局》通过钉钉官方命令行工具 **DWS CLI（DingTalk Workspace CLI，`dws`）** 接入钉钉群聊，属于**洁净室纯只读采集器**。后端代码仅调用以下 3 条只读查询命令，**绝不执行发消息、建群或任何写入操作**：
> 1. 登录态检测：`dws auth status --readonly --format json`（只读本地快照，不抢认证锁）
> 2. 群列表查询：`dws chat +chat-list --types group --page-size 100 --page-all --format json`
> 3. 群消息拉取：`dws chat +chat-messages --conversation-id <cid> --start <iso> --end <iso> --page-all --max-items <n> --format json`

工作台在「情报源 → 钉钉」提供 2 种适配器（对应 `config/settings.yaml` 的 `sources.dingtalk.adapter`）：

| 适配器（界面名称 / 配置值） | 适用场景 | 说明 |
|---|---|---|
| **钉钉官方 dws CLI（只读）**（`dingtalk.dws_cli`，默认推荐） | 日常自动采集自己所在钉钉群的消息 | 走官方 OAuth 授权，支持多组织 `profile` 精准隔离 |
| **导入聊天记录文件**（`dingtalk.file_import`） | 暂不安装 `dws` 或临时导入导出文本 | 拖入文件/粘贴文本，或放入 `data/inbox/dingtalk/` |

---

## 一、安装钉钉官方 `dws` CLI

> 本仓库不附带 `dws` 二进制，请从钉钉官方仓库（[DingTalk-Real-AI/dingtalk-workspace-cli](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli)）安装。工作台已实测兼容 `dws v1.0.70` 及以上版本。

### 方式 1：官方一键安装脚本（推荐）

- **Windows（PowerShell）**：
  ```powershell
  # GitHub 官方源
  irm https://raw.githubusercontent.com/DingTalk-Real-AI/dingtalk-workspace-cli/main/scripts/install.ps1 | iex

  # 国内网络可改用 Gitee 官方镜像源
  irm https://gitee.com/DingTalk-Real-AI/dingtalk-workspace-cli/raw/main/scripts/install.ps1 | iex
  ```
- **macOS / Linux（Bash / Zsh）**：
  ```bash
  # GitHub 官方源
  curl -fsSL https://raw.githubusercontent.com/DingTalk-Real-AI/dingtalk-workspace-cli/main/scripts/install.sh | sh

  # 国内网络可改用 Gitee 官方镜像源
  curl -fsSL https://gitee.com/DingTalk-Real-AI/dingtalk-workspace-cli/raw/main/scripts/install.sh | sh
  ```

### 方式 2：通过 npm 全局安装（需已安装 Node.js）

```bash
npm install -g dingtalk-workspace-cli
```

### 验证安装并获取 `cli_path`

安装完成后**重开一个终端窗口**，运行：

```powershell
dws version
```

如果工作台启动时找不到 `dws`（例如未重启桌面或 `PATH` 未刷新），用下面的命令查出完整绝对路径，稍后填进工作台「**dws 命令路径（`cli_path`）**」：

```powershell
# Windows PowerShell 查 dws 绝对路径
(Get-Command dws).Source
# 或
where.exe dws
```

```bash
# macOS / Linux 查 dws 绝对路径
which dws
```

> 后续如需升级 `dws`，直接在终端运行 `dws upgrade` 即可。

---

## 二、执行 `dws auth login` 完成授权

在终端运行官方登录命令：

```powershell
# 1. 本机有浏览器（推荐，默认 OAuth Loopback 回调）
dws auth login

# 如需顺带一次性授权官方推荐权限，可加 --recommend：
dws auth login --recommend
```

其他特殊环境参数：
- **远程 SSH / 无图形界面环境**：使用设备流 `dws auth login --device`，按终端提示的短链接和 `user_code` 在任意浏览器完成扫码确认；
- **钉钉国际版（`.io` 区域）**：使用 `dws auth login --intl`（后续业务命令会自动按对应 profile 路由，无需再加 `--intl`）。

登录完成后，用与工作台完全一致的只读检查命令验证登录态：

```powershell
dws auth status --readonly --format json
```

看到 `authenticated` 不为 `false` 且输出你的用户/组织信息，即表示授权成功。

---

## 三、多组织 `profile` 查法与配置（必看）

钉钉账号经常同时加入了多个企业/组织，`dws` 支持在同一台电脑上同时登录并保存多个组织身份（每个 profile 由 `corpId + userId` 唯一确定）。

### 1. 列出本机所有已登录组织 Profile

在终端运行：

```powershell
dws profile list
# 或输出结构化 JSON 查看精确字段：
dws profile list --format json
```

输出会列出本机每一个已登录账号对应的：
- 组织名称（`corpName`）与组织 ID（`corpId`，通常 `ding` 开头）
- 成员姓名（`userName`）与成员 ID（`userId`）
- 组合选择器（`profile`）：形如 **`<corpId>:<userId>`**（例如 `dingxxxxxxxxxxxxxxxx:user_xxxxxxxx`）
- 当前是否默认激活及 Token 有效期状态

### 2. 工作台「组织 Profile（`profile`）」该怎么填？

- **只登录了 1 个组织**：直接**留空**，工作台默认使用当前激活组织。
- **登录了多个组织（或同组织多账号）**：
  - 强烈推荐把 `dws profile list` 返回的精确 **`<corpId>:<userId>`** 填进工作台的「**组织 Profile**」输入框；
  - 也兼容只填 `corpId`（需该组织下只有一个默认账号）或 `corpName:userName`；
  - 填写后，工作台每次执行命令都会自动附带 `dws --profile <你填的值> ...`，**只作用于本次只读采集，不会改写你在终端里 `dws` 的全局默认组织**！
- **需要新增另一个组织登录**：终端再跑一次 `dws auth login` 并在浏览器选择另一个企业授权即可，不会覆盖已有组织的登录态。

### 3. 终端预先验证指定组织的群列表

填进工作台前，可以先在终端跑一遍只读查询，10 秒确认该组织能看到你的目标群：

```powershell
# 单组织（默认组织）
dws chat +chat-list --types group --page-size 20 --format json

# 多组织（把 <corpId>:<userId> 换成 profile list 返回的实际值）
dws --profile "<corpId>:<userId>" chat +chat-list --types group --page-size 20 --format json
```

---

## 四、在工作台配置 `dingtalk.dws_cli`（全字段核对）

打开工作台（`http://127.0.0.1:8765`）→「**情报源**」→ 切到「**钉钉**」标签页：

1. 打开右上角「**启用**」开关。
2. 采集适配器选择 **钉钉官方 dws CLI（只读）**（`dingtalk.dws_cli`）。
3. 按表逐项核对配置（对应 `config/settings.yaml` 中 `sources.dingtalk.dws_cli.*`）：

| 页面字段名 | 配置键 | 类型 / 默认值 | 去哪查 & 怎么填 |
|---|---|---|---|
| **dws 命令路径** | `cli_path` | 文本，默认留空 | 留空时自动从系统 `PATH` 查找 `dws`；若找不到或装了多版本，填入第一步 `(Get-Command dws).Source` / `which dws` 查到的完整路径（支持 `~` 与环境变量） |
| **组织 Profile** | `profile` | 文本，默认留空 | 单组织留空；多组织填第三步 `dws profile list` 返回的 `<corpId>:<userId>` |
| **单次命令超时（秒）** | `timeout_sec` | 数字，默认 `60` | 单次调用 `dws` 的超时时间；群数量极多或高活跃大群拉取超时时，可调大至 `120` |

4. 点击「**保存配置**」→「**测试连接**」。看到状态变绿「`dws CLI 只读通道可用（<你的名字或组织名>）`」即接通。
5. 点击下方「**刷新群列表**」，将需要分析的钉钉群开启「**白名单**」；如涉及公司内部机密或签约客户群，请同步开启「**🔒 涉密 NDA**」开关，触发四闸物理级隔离，确保绝不混入公开日报与公开导出流。

---

## 五、备选：导入聊天记录文件 & 关于钉钉推送

- **文件导入降级**：如果企业限制 CLI 授权，可将聊天导出文件（JSON / JSONL / CSV / TXT / ZIP）拖入「情报源 → 钉钉」右侧导入区，或放进 `data/inbox/dingtalk/` 并将适配器切换为 **导入聊天记录文件**（`dingtalk.file_import`）。
- **关于钉钉消息推送**：当前版本钉钉主要作为「只读情报源」采集群消息，暂未内置独立钉钉群 Webhook 推送通道；推送通知推荐使用 [推送通道配置指南（SETUP_PUSH.md）](SETUP_PUSH.md) 中的飞书、企业微信、SMTP 邮箱或微信提醒通道，并可随时在「情报档案」导出 Markdown / HTML / Word 分享到钉钉群。

---

## 六、常见问题排查

| 提示 / 现象 | 常见原因 | 排查与解决方法 |
|---|---|---|
| `没有找到钉钉官方 dws 命令` | 未安装 `dws`，或安装后未重启工作台导致进程 `PATH` 没更新 | 按第一步安装后重启工作台，或直接把 `(Get-Command dws).Source` / `which dws` 得到的绝对路径填到「dws 命令路径」保存 |
| `dws 尚未登录` / 测试连接显示中断 | 从未执行登录，或本地 Token 已过期失效 | 在终端执行 `dws auth login` 重新扫码授权（多组织可加 `--profile <corpId>`），完成后再点「测试连接」 |
| 连接正常但「刷新群列表」找不到目标群 | 登录了多个组织，工作台读到了另一个默认组织 | 运行 `dws profile list` 核对目标群所在组织，把对应的 `<corpId>:<userId>` 填进「组织 Profile」保存后重新刷新 |
| `dws 调用失败` 提示缺少某项权限或命令不支持 | 1. `dws` 版本过旧；<br>2. 授权时未勾选消息/群聊权限或企业未放行 | 1. 运行 `dws upgrade` 升级到最新版；<br>2. 运行 `dws auth login --recommend` 重新授权，或联系钉钉企业管理员确认接口权限 |
| `dws 执行超时（60 秒）` | 所在群数极多、单群消息量大，或本机代理异常 | 1. 在工作台将 `timeout_sec` 调大到 `120` 或 `180`；<br>2. 在终端运行 `dws config network --help` 检查本机代理设置，并用 `dws auth status --readonly` 测试连通速度 |
| `dws auth status` 返回多候选重名错误 | 两个组织或账号同名，只填了简称 | 改填 `dws profile list` 返回的唯一 `<corpId>:<userId>` 精准选择器 |

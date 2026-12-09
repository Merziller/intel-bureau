# 飞书接入指南

《禾杨情报局》通过飞书官方命令行工具 **lark-cli**（npm 包 `@larksuite/cli`）以**只读方式**采集飞书群消息，并可复用同一套工具向飞书私聊、群聊或飞书知识库推送「每日风向标」。

工作台支持两种读取身份（对应 `sources.feishu.lark_cli.identity`）：

| 读取身份 | 能读哪些群 | 授权与前置条件 | 推荐度 |
|---|---|---|---|
| **用户身份（`user`，默认）** | 你本人所在的全部群（含历史群，无需拉机器人进群） | 浏览器扫码完成一次 OAuth 授权，支持一键运行 `飞书重新授权.bat` 续期 | **强烈推荐** |
| **机器人身份（`bot`）** | 仅能读取已把该应用机器人拉进去的群 | 需在飞书开发者后台给应用开通群消息权限，并手动把机器人拉入每个目标群 | 仅在不便用个人授权时选用 |

---

## 一、安装与初始化 lark-cli

> 本仓库**不附带**第三方二进制。安装脚本会从官方源下载并校验 SHA-256。

### 1. 安装 lark-cli

- **Windows（需要 Node.js 20+）**：
  - 方式 1：双击项目根目录的 `安装接入工具.bat`，输入 `3`。
  - 方式 2：在项目根目录打开 PowerShell 执行：
    ```powershell
    powershell -ExecutionPolicy Bypass -File scripts\tools\get-lark-cli.ps1
    ```
    脚本会将 `@larksuite/cli@1.0.100` 安装到 `third_party\tools\lark-cli\`，完成后自动打印版本与当前登录状态。
- **macOS（自动识别 arm64 / amd64，无需 npm）**：
  - 双击 `安装接入工具.command` 选 `3`，或运行：
    ```bash
    bash scripts/tools/install-bundled-tools-mac.sh feishu
    ```
    二进制会解压到 `third_party/tools/lark-cli/bin/lark-cli`。

> 如果你本机此前已经全局装过 `lark-cli`，工作台也能直接复用。自动查找顺序：工作台填写的 `cli_path` → 系统 `PATH` → `third_party/tools/lark-cli/`（Windows 会自动穿透 `.cmd` 外壳定位原生 `lark-cli.exe`）→ 本机其它工具自带的 `lark-cli`。

### 2. 首次初始化飞书应用（`config init`）

如果你是第一次在本机使用 `lark-cli`、尚未绑定飞书自建应用，请先执行一次初始化向导（已经配置过则跳过）：

```powershell
# Windows（项目内安装路径）
third_party\tools\lark-cli\node_modules\@larksuite\cli\bin\lark-cli.exe config init
```

```bash
# macOS（项目内安装路径）
third_party/tools/lark-cli/bin/lark-cli config init
```

按终端和浏览器提示完成应用创建/绑定即可。

---

## 二、用户身份授权（`identity=user`，推荐）

### 方式 1：一键双击 `飞书重新授权.bat`（最省心）

首次授权或后续刷新令牌过期时，直接双击项目根目录的：

- **Windows**：`飞书重新授权.bat`（底层调用 `scripts\feishu-reauth.ps1`）
- **macOS**：`飞书重新授权.command`（底层调用 `scripts/feishu-reauth-mac.sh`）

脚本会自动完成三步闭环：
1. 调用 `lark-cli auth login --domain im,docs --no-wait --json` 生成设备流授权链接（有效期 10 分钟），并自动在默认浏览器中打开；
2. 等待你在浏览器确认登录本人飞书账号并点击「**授权**」（此期间不要关闭终端窗口）；
3. 授权完成后打印：
   - **访问令牌到期时间（`expiresAt`）**：约 2 小时，到期后 `lark-cli` 会自动用刷新令牌无感续期，无需人工干预；
   - **刷新令牌到期时间（`refreshExpiresAt`）**：通常约 7 天，过期前或过期后再双击本脚本即可；
   - 若工作台正在运行，脚本会自动调用 `/api/platforms/feishu/test` 刷新连接状态，**工作台不需要重启**。

> **实用脚本参数**（命令行调试用）：
> - Windows：`powershell -ExecutionPolicy Bypass -File scripts\feishu-reauth.ps1 -StatusOnly`（只查状态）、`-NoBrowser`（只打印链接不弹窗）、`-UrlOnly`（只生成链接测试）；
> - macOS：`bash scripts/feishu-reauth-mac.sh --status-only` / `--no-browser` / `--url-only`。

### 方式 2：终端手动授权（需要飞书知识库树时必看）

> **重要提示**：`飞书重新授权.bat` 默认授权 `im,docs` 两个域（满足「采集群消息 + 写单篇云文档」）。如果你还要使用「飞书文档 / 知识库」推送通道的默认 **知识库树（`wiki`）** 模式，请在终端运行一次带 `wiki` 域的授权命令：

```powershell
# 同时授权：消息采集 + 云文档 + 知识库树（最全推荐）
lark-cli auth login --domain im,docs,wiki

# 仅采集群消息（最小权限）
lark-cli auth login --domain im
```

（如未加入 `PATH`，请把 `lark-cli` 替换为第一步安装得到的完整可执行文件路径。）

授权后运行以下命令核对状态：

```powershell
lark-cli auth status --json
```

看到 `identities.user.status` 为 `ready`（或 `needs_refresh` 且 `refreshExpiresAt` 尚未过期）即表示可用。

---

## 三、完整权限清单核对

下表按真实代码调用核对所需权限；缺权限时，工作台测试或投递结果会准确报出缺少的权限名称：

| 业务场景 | 对应命令 / 身份 | 所需权限（Scope） | 授权方式 |
|---|---|---|---|
| **采集飞书群列表（用户身份）** | `im +chat-list --as user` | `im:chat:read` | `lark-cli auth login --domain im` |
| **采集飞书群消息与附件（用户身份）** | `im +chat-messages-list --as user`<br>`im +messages-resources-download --as user` | `im:message.group_msg:get_as_user`（及 `im` 域资源读取权限） | `lark-cli auth login --domain im` |
| **采集飞书群（机器人身份）** | `im +chat-list --as bot`<br>`im +chat-messages-list --as bot` | `im:chat:read`、`im:message.group_msg` | 飞书开发者后台给应用开通并发布版本，且将机器人拉入目标群 |
| **应用机器人推送私聊/群消息** | `im +messages-send --as bot` | `im:message:send_as_bot`（及 `im:message`） | 开发者后台开通，且接收用户在应用可用范围内 / 机器人在目标群内 |
| **写入飞书知识库树（`wiki` 模式）** | `wiki +space-list` / `+space-create`<br>`wiki +node-list` / `+node-create` / `+node-get` | `wiki:space:retrieve`（或 `wiki:wiki:readonly`）<br>`wiki:space:write_only`（或 `wiki:wiki`，仅用户身份可建空间）<br>`wiki:node:retrieve`、`wiki:node:create`、`wiki:node:read` | `lark-cli auth login --domain im,docs,wiki` |
| **创建/更新云文档与插图** | `docs +create` / `docs +update` | `docs` 域建文档、编辑与上传素材权限（如 `docx:document:create`） | `lark-cli auth login --domain im,docs,wiki` |

> 若仅缺某几个具体权限，可直接按报错提示补授权：
> ```powershell
> lark-cli auth login --scope "im:chat:read im:message.group_msg:get_as_user"
> ```
> 若提示权限「未获批（missing）」，需联系飞书企业管理员在开发者后台审批通过应用权限并发布新版应用。

---

## 四、在工作台配置 `feishu.lark_cli`（全字段核对）

打开工作台（`http://127.0.0.1:8765`）→「**情报源**」→「**飞书**」标签页：

1. 打开右上角「**启用**」开关。
2. 采集适配器选 **飞书官方 lark-cli**（`feishu.lark_cli`）。
3. 核对全部配置项（对应 `config/settings.yaml` 中 `sources.feishu.lark_cli.*`）：

| 页面字段名 | 配置键 | 类型 / 默认值 | 去哪查 & 怎么填 |
|---|---|---|---|
| **读取身份** | `identity` | 下拉选择，默认 `user` | 推荐 **用户身份（`user`）**；若只让机器人读指定群，选 **机器人身份（`bot`）** |
| **lark-cli 路径** | `cli_path` | 文本，默认留空 | 留空自动查找；仅在装了多个版本或自动找不到时，填入 `lark-cli.exe` / `lark-cli` 的绝对路径（尽量填原生可执行文件，不要填 `.cmd` 外壳） |
| **单次命令超时（秒）** | `timeout_sec` | 数字，默认 `120` | 单次 `lark-cli` 调用超时秒数；超大活跃群历史拉取超时时可调大至 `180` 或 `240` |

4. 点击「**保存配置**」→「**测试连接**」，看到「`lark-cli 用户身份可用（<你的名字>）`」即接通。
5. 点击下方「**刷新群列表**」，为要采集的群开启「**白名单**」；涉及内部机密或签约群请同时打开「**🔒 涉密 NDA**」开关启动四闸物理级隔离。

> **技术说明**：`lark-cli` 返回的消息 `create_time` 只精确到分钟。工作台会自动把采集窗口起点按分钟向下取整避免漏采，再按飞书 `message_id` 精确去重。

---

## 五、怎么查飞书群 ID（`oc_...`）和个人 `open_id`（`ou_...`）

在配置「飞书应用机器人推送」或调试指定群时，常需要查 `oc_...` 和 `ou_...`：

1. **查飞书群 ID（`oc_...`）**：
   - **方法 A（最简单，在工作台直接看）**：在「情报源 → 飞书」点击「**刷新群列表**」，每个群名下方小字直接显示它的 `oc_xxxxxxxxxxxxxxxx` 群 ID。
   - **方法 B（命令行列出全部群）**：
     ```powershell
     lark-cli im +chat-list --as user --page-all --format json
     ```
     在返回的 `data.chats[]` 中查看 `chat_id`（`oc_` 开头）和 `name`。
   - **方法 C（按群名关键字搜索）**：
     ```powershell
     lark-cli im +chat-search --query "群名称关键字"
     ```
2. **查你自己的 `open_id`（`ou_...`）**：
   - 运行 `lark-cli auth status --json`，读取 `identities.user.openId`（`ou_` 开头）。
   - 如果尚未授权用户身份，也可在飞书开发者后台「API 调试台」查询。
3. **查知识空间 ID（`space_id`）**：
   - 运行 `lark-cli wiki +space-list --as user`，查看纯数字 `space_id`，或在浏览器打开飞书知识空间设置页从地址栏查看。

---

## 六、飞书推送与飞书知识库配置

关于**飞书文档 / 知识库（`feishu_doc`）**、**飞书群机器人 Webhook（`feishu_webhook`）** 与 **飞书应用机器人（`feishu_app`）** 三种推送通道的完整字段说明与排错，请查阅 [推送通道配置指南（SETUP_PUSH.md）](SETUP_PUSH.md)。

---

## 七、备选：导入聊天记录文件

如果企业暂未开放自建应用审批，也可将导出的聊天记录（JSON / JSONL / CSV / TXT / ZIP）拖入「情报源 → 飞书」右侧导入区，或放入 `data/inbox/feishu/` 并把适配器切为 **导入聊天记录文件**（`feishu.file_import`）。

---

## 八、常见问题排查

| 提示 / 现象 | 常见原因 | 解决方法 |
|---|---|---|
| `没有找到 lark-cli` | 尚未安装或不在自动搜索路径 | 运行 `scripts\tools\get-lark-cli.ps1`（macOS 跑 `install-bundled-tools-mac.sh feishu`），或在 `cli_path` 填入完整路径 |
| `飞书用户授权已过期或尚未登录` / `刷新令牌失效` | 7 天刷新令牌已过期，或首次未授权 | 双击根目录 `飞书重新授权.bat`（macOS 双击 `飞书重新授权.command`）重新授权，工作台无需重启 |
| 显示 `访问令牌待自动续期`（状态仍为绿色正常） | 2 小时访问令牌到期，但 7 天刷新令牌仍有效 | **正常现象**，下次采集时 `lark-cli` 会自动无感续期，无需操作 |
| `用户身份可用，但缺少权限：im:chat:read、im:message.group_msg:get_as_user` | 授权时未包含 `im` 域或应用未审批对应权限 | 运行 `lark-cli auth login --domain im,docs,wiki`；若提示未获批，请管理员在飞书开发者后台审批并发布应用 |
| `机器人身份可用，但机器人不在任何群里` / `不在该会话中`（错误码 `230002`/`232011`/`232033`） | 选用 `bot` 身份但未将应用机器人拉进目标群 | 在飞书群设置 → 群机器人 → 添加你的应用机器人；或把读取身份改回推荐的 `user` |
| `飞书接口限流`（错误码 `99991400` / `11232` / `230020`） | 短时间高频拉取或并发群数过多 | 稍候片刻重试；避免短时间连续多次全量手动重跑 |
| `当前 lark-cli 是 .cmd 外壳，参数里含有命令行特殊字符，已拒绝执行` | `cli_path` 手动指向了 npm 的 `lark-cli.cmd` | 清空 `cli_path` 让程序自动定位原生 `lark-cli.exe`，或手动改为 `...\@larksuite\cli\bin\lark-cli.exe` |
| `lark-cli 执行超时` | 群消息体量极大或网络代理波动 | 在「情报源 → 飞书」调大 `单次命令超时（秒）`（如 `180`），并检查本机网络 |

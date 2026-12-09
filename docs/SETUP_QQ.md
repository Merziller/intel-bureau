# QQ 接入指南（OneBot 11 保姆级配置）

《禾杨情报局》不绑定某一家 QQ 框架，只依赖标准 **OneBot 11 HTTP 协议**：
- **主动拉取（必选）**：通过 `POST /get_login_info`、`POST /get_group_list`、`POST /get_group_msg_history` 读取白名单群消息（以及媒体附件的 `get_image` / `get_file`）；
- **实时上报（可选）**：OneBot 服务端通过 HTTP POST 将新群消息推送到工作台 `http://127.0.0.1:8765/api/ingest/onebot`；
- **日报推送（可选）**：通过 `POST /send_private_msg` / `POST /send_group_msg` 让小号把日报发给你的主号或指定群。

> **先看最关键的一条避坑说明（HTTP vs WebSocket）**：
> 工作台的「**OneBot HTTP 地址**」**只支持 OneBot 11 HTTP 服务端地址**（必须以 `http://` 或 `https://` 开头，本项目约定 `http://127.0.0.1:3010`），**不支持填写 `ws://` / `wss://`（正向或反向 WebSocket 地址）**！
> 如果你的 OneBot 框架目前只开了 WebSocket（如 `ws://127.0.0.1:3001`），请在它的网络配置里**额外开启一个「HTTP 服务端（HTTP Server）」**，并把 HTTP 端口填进工作台。

---

## 一、风控前置：务必使用「情报员小号」

所有 OneBot 11 实现均属于非官方 QQ 客户端接入方案，**存在被腾讯风控（限制登录、临时冻结）的可能**：

1. 准备一个**独立小号**专门登录 OneBot 服务端，**绝对不要登录你的主力 QQ 号**。
2. 用小号加入你要监控的目标 QQ 群。
3. 不要在同一个小号上挂自动回复、自动加群、刷屏群发等高频插件；本工作台只做只读拉取（以及可选的小号单聊主号发日报）。

---

## 二、常见 OneBot 11 实现选型

> 本仓库**不分发也不背书**任何 OneBot 11 实现，请按各自仓库最新说明自行下载安装并核对许可协议。

| 实现 | 支持平台 | 开源协议 | 说明 |
|---|---|---|---|
| **LuckyLilliaBot / LLOneBot**（[GitHub](https://github.com/LuckyLilliaDev/LuckyLilliaBot)） | Windows x64、macOS arm64、Linux x64/arm64 | GPL-2.0 | 带 WebUI 与 JSON 配置，需 Node.js 24+ |
| **Lagrange.OneBot** | Windows / Linux / macOS | GPL-3.0 | 独立协议实现，通过 `appsettings.json` 配置 |
| **SnowLuma**（[GitHub](https://github.com/TomyJan/SnowLuma)） | Windows x64、Linux x64/arm64 | 源码可见非商业许可 | 需按其文档安装；无 macOS 构建 |
| **NapCatQQ（历史存量）** | Windows / Linux | 已停更 | 官方仓库已归档下线，不再提供下载脚本；若你本机已有历史副本仍可按下方同结构配置 |

---

## 三、去哪找 HTTP 地址和 Token / `access_token`？（各框架逐一对照）

先在本机生成一个**强随机 Token**（不要用弱密码，也不要留空），稍后**服务端**和**工作台**两边填同一串：

```powershell
# Windows PowerShell 生成 32 位随机 Token
[guid]::NewGuid().ToString('N')
```

```bash
# macOS / Linux 生成 32 位随机 Token
uuidgen | tr -d '-' | tr 'A-Z' 'a-z'
```

> **安全铁律**：无论用哪家框架，HTTP 服务端的监听主机（Host）**务必填 `127.0.0.1`**，不要填 `0.0.0.0`，防止同局域网他人访问你的 QQ 接口。

---

### 1. NapCatQQ（及同结构 WebUI / `onebot11_<QQ号>.json`）

> **⚠️ 头号避坑（最常见的 401/403 根源）**：
> NapCat 有**两个完全不同的端口和 Token**，千万别搞混！
> - ❌ **WebUI 管理后台**（`config/webui.json`，默认端口 `6099`、控制台启动日志里打印的 `?token=xxx`）：**仅用于浏览器登录 WebUI 管理页面**，填进工作台一定会报 401/403 或「返回的不是 JSON」！
> - ✅ **OneBot 11 HTTP 服务端**（`config/onebot11_<小号QQ号>.json` 里的 `network.httpServers[]`，约定端口 `3010`）：这才是工作台要填的 **OneBot HTTP 地址** 和 **Token**！

#### 方法 A：在 NapCat WebUI 界面查看 / 新建

1. 浏览器打开 NapCat WebUI（通常为 `http://127.0.0.1:6099/webui`）并登录小号。
2. 左侧菜单进入「**网络配置**」→ 点击「**新建**」→ 选择 **HTTP 服务器（HTTP Server）**（不要选 WebSocket 服务器）：
   - **名称**：`bureau`
   - **启用**：打开
   - **Host**：`127.0.0.1`
   - **Port**：`3010`
   - **消息格式（`messagePostFormat`）**：`array`
   - **Token**：粘贴你刚生成的随机串（或复制已有 HTTP 服务器的 Token）
   - **启用 CORS / 启用 WebSocket**：关闭
   - 点击「**保存**」。
3. （可选）如需实时消息推送到大屏：在「网络配置」再点「新建」→ 选择 **HTTP 客户端（HTTP Client）**：
   - **名称**：`bureau-ingest`
   - **启用**：打开
   - **URL**：`http://127.0.0.1:8765/api/ingest/onebot`
   - **消息格式**：`array`
   - **上报自身消息**：关闭
   - **Token**：填写与上面 HTTP 服务器**完全相同**的随机串 → 保存。

#### 方法 B：直接在 NapCat 配置文件里找

打开 NapCat 安装目录下的 `config/onebot11_<小号QQ号>.json`（完整模板可直接参考仓库的 `scripts/tools/onebot-config-template.json`）：

```json
{
  "network": {
    "httpServers": [
      {
        "name": "bureau",
        "enable": true,
        "host": "127.0.0.1",
        "port": 3010,
        "enableCors": false,
        "enableWebsocket": false,
        "messagePostFormat": "array",
        "token": "<换成你的随机Token>",
        "debug": false
      }
    ],
    "httpClients": [
      {
        "name": "bureau-ingest",
        "enable": false,
        "url": "http://127.0.0.1:8765/api/ingest/onebot",
        "messagePostFormat": "array",
        "reportSelfMessage": false,
        "token": "<与上面相同的Token，用于生成X-Signature>",
        "debug": false
      }
    ]
  }
}
```

- 对应工作台「**OneBot HTTP 地址**」：`http://<httpServers.host>:<httpServers.port>`（即 `http://127.0.0.1:3010`）
- 对应工作台「**Token**」：`httpServers[0].token`
- 修改 JSON 文件后务必**重启 NapCat** 让配置生效。

---

### 2. LLOneBot / LuckyLilliaBot

#### 方法 A：在 WebUI 面板查看 / 配置

1. 启动程序并用小号扫码登录后，浏览器打开管理面板（常见默认地址 `http://127.0.0.1:3080`，注意 `3080` 是管理面板端口，**不是** OneBot API 端口）。
2. 进入 **OneBot 11 / Bot 配置** 页面，找到 **HTTP 服务（HTTP Server）**：
   - 打开「**启用**」开关；
   - **监听地址（Host）**：`127.0.0.1`；
   - **端口（Port）**：建议填 `3010`（如果是默认 `3000` 也可以，工作台填 `http://127.0.0.1:3000` 保持一致即可）；
   - **消息格式**：选 `array`（消息段）；
   - **Token（访问令牌 / Access Token）**：填入你的随机串并点击「**保存**」（按提示重启生效）。
3. （可选）实时上报：在 **HTTP 事件上报（HTTP Post / HTTP Client）** 填入上报地址 `http://127.0.0.1:8765/api/ingest/onebot`，Token / Secret 填相同值。

#### 方法 B：在配置文件里找

打开程序目录下的 `data/config_<小号QQ号>.json`（不同版本也可能在 `config/` 目录下），找到 `ob11.connect` 数组里 `"type": "http"` 的节点（**不要看 `"type": "ws"` 或 `"ws-reverse"` 节点**）：

```json
{
  "ob11": {
    "enable": true,
    "connect": [
      {
        "type": "http",
        "enable": true,
        "host": "127.0.0.1",
        "port": 3010,
        "token": "<换成你的随机Token>",
        "reportSelfMessage": false,
        "messageFormat": "array"
      }
    ]
  }
}
```

- 对应工作台「**OneBot HTTP 地址**」：`http://<host>:<port>`
- 对应工作台「**Token**」：该 `"type": "http"` 节点里的 `"token"`

---

### 3. Lagrange.OneBot

Lagrange.OneBot 通过根目录的 `appsettings.json` 管理通信实现，请打开 `appsettings.json` 找到 `"Implementations"` 数组：

```json
{
  "Implementations": [
    {
      "Type": "Http",
      "Host": "127.0.0.1",
      "Port": 3010,
      "AccessToken": "<换成你的随机Token>"
    },
    {
      "Type": "HttpPost",
      "Host": "127.0.0.1",
      "Port": 8765,
      "Suffix": "/api/ingest/onebot",
      "HeartBeatInterval": 5000,
      "HeartBeatEnable": false,
      "AccessToken": "",
      "Secret": "<与上面Token相同，或单独设为上报签名密钥>"
    }
  ]
}
```

对照关系（**严禁找错节点**）：
- **必须用 `"Type": "Http"`**（不要把 `"Type": "ForwardWebSocket"` 或 `"ReverseWebSocket"` 的端口填进工作台！）；
- 对应工作台「**OneBot HTTP 地址**」：`http://<Http.Host>:<Http.Port>`（例如 `http://127.0.0.1:3010`；若保留默认 `8080` 则工作台填 `http://127.0.0.1:8080`）；
- 对应工作台「**Token**」：`"Type": "Http"` 中的 **`AccessToken`**；
- 如果同时配置了 `"Type": "HttpPost"` 实时上报：
  - `Suffix` 必须填 `/api/ingest/onebot`；
  - `Secret` 对应请求头 `X-Signature: sha1=...`。若 `Secret` 与 `AccessToken` 相同，工作台「上报签名密钥」留空即可；若设了不同的 `Secret`，把它填进工作台「**上报签名密钥**」。
- 保存 `appsettings.json` 后重启 Lagrange.OneBot 生效。

---

### 4. SnowLuma 及其他 OneBot 11 实现

只要框架支持标准 OneBot 11 正向 HTTP 接口，按同一套规则即可：
1. 在其 WebUI 或配置文件中启用 **OneBot 11 HTTP Server（正向 HTTP）**，主机 `127.0.0.1`、端口 `3010`（或任意未占用端口）、消息格式 `array`；
2. 设置并复制它的 `token` / `access_token`；
3. （可选）在 HTTP 上报（HTTP Post / Client）填入 `http://127.0.0.1:8765/api/ingest/onebot`，签名密钥与上面保持一致。

---

## 四、在工作台填写 `qq.onebot` 配置（全字段核对）

打开工作台（`http://127.0.0.1:8765`）→「**情报源**」→「**QQ**」标签页：

1. 打开右上角「**启用**」开关。
2. 采集适配器选择 **OneBot 11（QQ）**（`qq.onebot`）。
3. 按下表逐项填写：

| 页面字段名 | 配置键 | 类型 / 存储位置 | 怎么填 |
|---|---|---|---|
| **OneBot HTTP 地址** | `base_url` | URL，默认 `http://127.0.0.1:3010`（存 `config/settings.yaml`） | 填第三步 OneBot **HTTP 服务端**的 `http://127.0.0.1:<端口>`；**不要填 `ws://`，不要填 WebUI 端口，末尾不要加 `/get_login_info`** |
| **Token** | `token` | 密钥（存 `config/secrets.yaml`） | 填第三步 OneBot HTTP 服务端的 `token` / `AccessToken`（手工编辑 `secrets.yaml` 时也向下兼容 `access_token` 键名）。工作台请求时以 `Authorization: Bearer <token>` 发送 |
| **上报签名密钥** | `report_secret` | 密钥，可选（存 `config/secrets.yaml`） | 留空时默认复用上面的 `Token` 校验实时上报的 `X-Signature: sha1=...`；仅当你的 HTTP 上报（如 Lagrange `HttpPost.Secret`）单独设了不同密钥时才填写 |
| **每页条数** | `page_size` | 数字，默认 `50`（范围 `10~200`，存 `config/settings.yaml`） | 调用 `get_group_msg_history` 回溯历史消息时每次拉取条数，一般保持默认 `50` |

4. 点击「**保存配置**」→「**测试连接**」。看到「`已连接 OneBot 11 服务端，登录账号 <昵称>（<QQ号>）`」即成功。
5. 点击下方「**刷新群列表**」，勾选需要采集的群加入「**白名单**」；签约群或机密群可打开「**🔒 涉密 NDA**」开关开启四闸物理级隔离。

> **实时上报安全边界**：工作台 `POST /api/ingest/onebot` 仅接受本机回环地址（`127.0.0.1` / `::1`），单次上限 2 MB；**非白名单群的上报消息会直接丢弃不落库**（仅登记群名方便你在界面里加白名单）。

---

## 五、报错 401 / 403 与常见问题完整排查

### 1. 遇到 HTTP 401 / 403 怎么定位？

请先分清报错发生在**哪一边**：

#### 场景 A：工作台点「测试连接」或采集时报错 `服务端拒绝访问：token 不正确`（HTTP 401 / 403 或 `retcode: 1403`）

逐项核对以下 5 点（99% 的 401/403 都在这里）：

1. **填错了 WebUI Token（最高频！）**：检查你是不是把 NapCat `webui.json`（6099 端口）或 LLOneBot 面板密码（3080 端口）填进来了？必须改为 OneBot **HTTP 服务端**里的 `token` / `AccessToken`！
2. **首尾空格 / 多余字符 / 掩码未覆盖**：编辑过密钥后，重新纯文本粘贴 Token（不要带引号、换行或空格），点「**保存配置**」后再点「**测试连接**」。
3. **改了 JSON 没重启 OneBot**：如果你直接编辑了 `onebot11_<QQ>.json` / `config_<QQ>.json` / `appsettings.json`，必须重启 OneBot 服务端才能加载新 Token。
4. **服务端开了多个端口**：核对 `base_url` 的端口号对应的究竟是哪一条 HTTP Server 配置，防止连到了另一条不同 Token 的实例。
5. **10 秒命令行直连自检**（绕开工作台直接验证 OneBot 服务端）：
   ```powershell
   # Windows PowerShell（把 <你的Token> 和端口换成你的实际值）
   Invoke-RestMethod -Uri "http://127.0.0.1:3010/get_login_info" -Method Post `
     -Headers @{ "Authorization" = "Bearer <你的Token>" } -ContentType "application/json" -Body "{}"
   ```
   ```bash
   # macOS / Linux
   curl -i -X POST http://127.0.0.1:3010/get_login_info \
     -H "Authorization: Bearer <你的Token>" -H "Content-Type: application/json" -d "{}"
   ```
   - 返回 `"status":"ok"` 且有 `user_id`：说明 OneBot 服务端完全正常，直接把这组 URL 和 Token 原样填进工作台保存即可；
   - 命令行本身也报 `401` / `403`：说明 OneBot 服务端内存里生效的 Token 不是这串，请回查第三步配置文件并重启服务端。

#### 场景 B：OneBot 实时上报日志报 HTTP `401`（`bad_signature`：`OneBot 上报签名校验失败`）

- **原因**：OneBot 发向 `http://127.0.0.1:8765/api/ingest/onebot` 的请求头 `X-Signature: sha1=<HMAC-SHA1>`（或 `Authorization`）与工作台保存的密钥不一致。
- **解决**：
  - NapCat / LLOneBot：确保「HTTP 客户端（上报）」里的 `token` 与工作台「Token」（或「上报签名密钥」）逐字一致；
  - Lagrange.OneBot：确保 `HttpPost` 里的 **`Secret`**（不是只填 `AccessToken`）与工作台「上报签名密钥」（若留空则与「Token」）一致；
  - 修改后两边都保存/重启一次。

#### 场景 C：OneBot 实时上报日志报 HTTP `403`（`loopback_only`：`实时上报只接受本机地址`）

- **原因**：出于本地安全防护，`/api/ingest/onebot` 拒绝所有非本机回环地址（非 `127.0.0.1` / `::1`）的来源 IP。
- **常见诱因**：OneBot 跑在局域网另一台电脑，或跑在 Docker 默认桥接网络（容器出口 IP 为 `172.17.x.x`）。
- **解决**：同机原生部署用 `127.0.0.1`；Docker 容器改用 `--network host`；若必须跨机部署，请关闭实时上报，改用工作台定时主动拉取（主动拉取同样完整不漏消息）。

### 2. 其他常见报错对照表

| 报错提示 | 原因 | 解决方法 |
|---|---|---|
| `连不上 OneBot 11 服务端（http://127.0.0.1:3010）` | OneBot 未启动、未开启 HTTP 服务端、端口不对，或防火墙拦截 | 核对 OneBot 进程已运行、HTTP Server 已启用且端口一致 |
| `返回的不是 JSON（HTTP 200/404），请确认地址指向 OneBot 11 HTTP 服务端` | 误填了 WebUI 管理后台地址（如 `:6099`、`:3080`）或填了 WebSocket 端口 | 改填「HTTP 服务端（HTTP Server）」的端口 |
| `地址必须以 http:// 或 https:// 开头` | 误把 `ws://127.0.0.1:3001` 填进来了 | 在 OneBot 里启用 HTTP 服务端，填入 `http://127.0.0.1:<HTTP端口>` |
| `服务端已运行，但 QQ 尚未登录` / `retcode 104` | 小号掉线或未完成扫码 | 打开 OneBot 界面重新扫码登录小号 |
| `服务端不支持接口 get_group_msg_history（HTTP 404 / retcode 1404）` | 所选 OneBot 实现未实现历史拉取扩展或版本过旧 | 升级 OneBot 实现到最新版，或开启实时上报兜底 |
| `服务端找不到更早的消息` | 本机 QQ 仅缓存了最近一部分群记录 | 正常现象；开启第四步的「实时上报」即可持续留存不遗漏 |

---

## 六、QQ 主号接收日报与文件导入降级

- **让小号把日报私聊发给主号**：先让小号与主号**互为好友**，然后在工作台「推送通道」新增 **QQ（OneBot 11）** 通道，详细字段与分段限制见 [推送通道配置指南（SETUP_PUSH.md）](SETUP_PUSH.md)。
- **不想部署任何 QQ 框架时**：把导出的聊天记录（ChatLab / WDA / WeFlow JSON、CSV、TXT 或复制粘贴的文本）直接拖入「情报源 → QQ」右侧导入区，或放入 `data/inbox/qq/` 并将适配器切换为 **导入聊天记录文件**（`qq.file_import`）。

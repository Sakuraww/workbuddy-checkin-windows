# WorkBuddy 每日签到 · 开发与构建文档

> 版本 1.1 ｜ 最后更新 2026-11-07 22:45
> 适用系统：macOS 10.13+（Apple Silicon / Intel 均可）
> 运行时：Python 3.9+（仅标准库）、系统 `/usr/bin/openssl`、Tk ≥ 8.6（仅图形界面需要）
> 文档覆盖：功能与界面、技术架构、源码结构、三平台接口与凭据链路、从零构建与部署、DMG 打包、定时任务、命令行、验证、排障、已知限制
> 项目目录：`~/开发台/workbuddy-checkin/` 图形入口：`~/开发台/WorkBuddy签到.app`
> 配套文件：`accounts.example.json`（配置模板）、`com.workbuddy.daily-checkin.plist.example`（launchd 模板）

⚠️ **`accounts.json` / `tokens.txt` 等同于账号密码。** 本文档所有示例一律使用占位值；不要提交到仓库、不要发给别人、截图前先遮掉令牌和手机号。

---

## 目录

1. [这个应用是什么](#一这个应用是什么)
2. [界面与交互](#二界面与交互)
3. [技术架构](#三技术架构)
4. [源码结构](#四源码结构)
5. [数据来源：接口与鉴权链路](#五数据来源接口与鉴权链路)
6. [获取凭据：三条登录链路](#六获取凭据三条登录链路)
7. [从零构建与部署](#七从零构建与部署)
8. [配置、日志与数据文件](#八配置日志与数据文件)
9. [命令行模式](#九命令行模式)
10. [验证与测试](#十验证与测试)
11. [故障排查手册](#十一故障排查手册)
12. [已知限制与风险](#十二已知限制与风险)
13. [附录：命令速查与版本记录](#十三附录命令速查与版本记录)

---

## 一、这个应用是什么

一个跑在本机的每日签到助手：把多个平台、多个账号的登录态集中放在一份配置里，每天自动查状态、领奖励、失败补签，并给国际版额外跑一次「今日活跃」对话。

| 平台 | 站点 | 登录方式 | 奖励机制 |
|---|---|---|---|
| WorkBuddy 国内版 | `www.codebuddy.cn`（备用 `copilot.tencent.com`） | 手机号 + 短信验证码，直接换 JWT | 每日签到，连续第 7 天的连签奖励随签到接口一并发放，无需单独领 |
| WorkBuddy AI 国际版 | `www.workbuddy.ai` | Google / GitHub / X 设备授权 | ① 按档期开放的 `daily-checkin`；② 每日活跃奖励 Free 约 30 / Pro 约 50 积分，条件是当天至少一次模型调用，**次日发放** |
| Trae CN | `api.trae.cn` | 只读解密本机客户端 `storage.json` | 每日签到 + 额外积分，强校验设备号 |

设计取舍：

- **零第三方依赖**：只用 `urllib` / `tkinter` / `plistlib` / `hashlib` / `subprocess`，不需要 `pip install`，升级系统 Python 不会弄坏它。
- **凭据全在本地**：令牌写 `accounts.json`（权限 0600），界面、日志、终端都不回显；网络请求强制直连，不经过系统代理。
- **只调用官方接口**：不模拟点击、不破解客户端、不上传任何数据到第三方；所有请求都以用户本人的登录态发出。
- **幂等 + 可重试**：`.checkin_state.json` 记录当天进度，已完成的账号零请求跳过；失败的账号留给下一次定时任务补跑。
- **不打包 DMG**：本项目强依赖本机账号凭据和本机 Trae 客户端，属于个人工具，不适合分发；`~/开发台/WorkBuddy签到.app` 只是一个带图标的启动器壳。

当前（2026-11-07 22:42）配置里有 **7 个账号**：3 个国内版 + 1 个 Trae + 3 个国际版 Google 账号。国际版已端到端跑通：3 个账号都由浏览器设备授权添加成功，无需在本机安装或登录 WorkBuddy AI 客户端；当天保活全部成功（`deepseek-v4.1-flash` 返回 HTTP 200），并提示「当前无进行中的签到活动」（正常，见 5.4 / 6.5）。

---

## 二、界面与交互

启动 `WorkBuddy签到.app`（或 `备用启动器/控制台-命令行备用.command`）后的主窗口：

```
┌─ WorkBuddy 签到中心 ─────────────────────────────────────────────────┐
│  WorkBuddy 签到中心      账号 4 个 · 今日已签 4 · 定时 已启用   [刷新] │
├───────────────────────────────────┬──────────────────────────────────┤
│ 账号                              │ 操作                             │
│ 平台 │ 账号 │ 令牌 │ 今日 │ 连签  │ [    添加账号    ]                │
│ WorkBuddy │ 主号 │ 有效 │ 已签 │ 14│ [  删除选中账号  ]                │
│ Trae      │ …    │ 有效 │ 已签 │ — │ [    立即签到    ]  ← 主按钮      │
│                                   │ [    停用定时    ]                │
│                                   │ ─────────────────                │
│                                   │ 错峰设置（秒）                    │
│                                   │ 启动随机 [180] 间隔起 [5]         │
│                                   │ 间隔止 [10]      [  保存设置  ]   │
│                                   │ 提示文字区                        │
├───────────────────────────────────┴──────────────────────────────────┤
│ 运行日志                                               [清空日志]     │
│ [2026-11-07 …] 签到 · 4 个账号                                       │
└───────────────────────────────────────────────────────────────────────┘
```

**添加账号** 对话框顶部是平台下拉，三选一后表单随之切换：

| 选项 | 表单内容 | 结果 |
|---|---|---|
| WorkBuddy | 手机号 →「发送验证码」→ 输入验证码 →「完成登录」 | 追加 `tokens.txt`，再自动同步进 `accounts.json` |
| WorkBuddy AI | 「Google 授权登录」按钮 | 打开官方授权页；授权链接同时复制到剪贴板；令牌直接写 `accounts.json` |
| Trae | 「导入本机 Trae 账号」按钮 | 解密本机 `storage.json`，写入令牌 + 设备号 |

**定时开关** 不是自己造的循环：它用 `plistlib` 读模板、把 `checkin.py` / 日志路径改写成当前绝对路径，写到 `~/Library/LaunchAgents/com.workbuddy.daily-checkin.plist`，再 `launchctl bootstrap`；关闭就是 `bootout`。所以从界面启用比手工 `cp` plist 更稳（模板里写死了原机器的用户名）。

界面统一用 Tk 的 `clam` 主题 + 显式浅色配色，与系统深浅模式解耦——系统自带 Tk 8.5 在 macOS 深色模式下会把控件画成黑底黑字，整窗看似空白。

---

## 三、技术架构

```
   ~/开发台/WorkBuddy签到.app
        │  Contents/MacOS/launcher：挑一个 Tk>=8.6 的 Python
        │  exec <项目目录>/app.py
        ▼
   app.py  ── Tk 界面 / 账号管理 / 定时开关 / 运行日志
        │  subprocess（无界面脚本交给同一解释器）
        ├── checkin.py ──────► providers.py ──────► 官方 HTTPS 接口
        │       │                   ├─ WorkBuddy        (Bearer JWT)
        │       │                   ├─ WorkBuddyIntl    (Bearer + X-IDE-Type + 保活)
        │       │                   └─ Trae             (Cloud-IDE-JWT + x-device-id)
        │       └─ .checkin_state.json（按 UTC+8 自然日的幂等缓存）
        ├── workbuddy_login.py       国内版短信取令牌
        ├── workbuddy_intl_login.py  国际版设备授权取令牌
        ├── trae_auth.py             本机 storage.json 只读解密
        └── add_account.py           tokens.txt 批量导入

   launchd ── /usr/bin/python3 checkin.py ──（每天 5 次，与界面互不依赖）
```

四个关键设计：

**1. provider 契约（新增平台只改一处）**　`providers.py` 里每个类实现 `status()` / `checkin()` / `refresh()`，全部返回 dict、不向上抛异常；可选的 `keepalive()` 是国际版专属。`checkin.py` 只看 `hasattr(prov, "keepalive")` 决定走哪条编排，界面按 `PROVIDERS` / `LABELS` 自动生成，不需要改 UI 代码。

**2. 两层状态缓存**　`key = "<platform>:<name>"`，文件按 UTC+8 日期整体失效。国内版 / Trae 只有「签到已处理」一层；国际版在记录里多一个 `keepalive: true/false`——因为**「领签到」和「当天发过一次模型调用」是两件事**，活动没开、奖励已领过，保活仍要跑。只有两层都完成，全局「零请求退出」短路才成立；保活失败会留到下次定时任务重试，且单独报告、不污染签到结果。

**3. 网络层三个刻意的行为**

- `OPENER` 用 `ProxyHandler({})` 强制直连，避免系统代理污染请求；
- 禁用 30x 重定向（国内版某些域名会 302 到登录页，跟随时会拿到 HTML 而非 JSON，代码会提示改 `base_url`）；
- 保活走 `http_stream_ok()`：SSE 是「无限流」，用 `resp.read()` 会一直等到生成结束；这里只等第一个字节确认服务端已接受，然后立刻断开，只看 HTTP 200。

**4. 错峰与日期**　启动随机等待默认 0–180 秒、账号间隔默认 5–10 秒；`--no-start-jitter` 只跳过启动等待（手动运行用），`--no-jitter` 全关（测试用）。「今天」一律按 UTC+8 计算，避免 UTC 机器上算错一天。

---

## 四、源码结构

### 4.1 核心（共 2,403 行 Python，全部零第三方依赖）

| 文件 | 行数 | 职责 |
|---|---:|---|
| `app.py` | 693 | Tk 图形界面：账号表格、三种添加账号表单、立即签到、定时开关、错峰设置、日志 |
| `checkin.py` | 368 | 命令行编排：读配置、按平台派发、幂等缓存、错峰、令牌写回、双层保活状态机 |
| `providers.py` | 561 | 平台适配层：HTTP 封装、三个 provider、请求头/返回码解析、免费模型保活 |
| `workbuddy_intl_login.py` | 295 | 国际版设备授权登录（v1.1 新增） |
| `workbuddy_login.py` | 187 | 国内版短信登录取令牌 |
| `trae_auth.py` | 160 | 从本机 Trae 客户端只读解密登录态与设备号 |
| `add_account.py` | 139 | 把 `tokens.txt` 批量导入 `accounts.json` |

### 4.2 配置、入口与资源

| 路径 | 说明 |
|---|---|
| `accounts.example.json` | 配置模板，三个平台各一段示例；**不要用模板直接跑**，复制成 `accounts.json` |
| `com.workbuddy.daily-checkin.plist.example` | launchd 模板，每天 09:05 / 12:05 / 15:05 / 18:05 / 21:05，`RunAtLoad=true` |
| `备用启动器/*.command` | 5 个双击入口：一键签到、添加账号、添加国际版账号、启用定时、控制台-命令行备用 |
| `assets/` | `icon.icns` / `icon.iconset` / `icon_1024.png` / `source/`，应用图标素材 |
| `../WorkBuddy签到.app` | 启动器壳：`Contents/MacOS/launcher`、`Contents/Info.plist`、`Contents/Resources/icon.icns` |

### 4.3 运行产物（不进版本库）

`accounts.json`、`tokens.txt`、`.checkin_state.json`（均 0600）、`checkin.log`、`checkin.err`、`launcher.log`、`__pycache__/`。

### 4.4 `.app` 放在哪里（v1.1 修正过）

`launcher` 用 `$(cd "$MACOS_DIR/../../.." && pwd)` 得到 `.app` 的**父目录**，然后 `exec "$APP_ROOT/app.py"`。原始版本假设 `.app` 与 `app.py` 同级（放在项目文件夹内）；如果把它移到开发台根目录，父目录变成 `~/开发台`，那里没有 `app.py`，双击会静默无窗口。

现在的启动器做了两步兼容：

```bash
if [ ! -f "$APP_ROOT/app.py" ] && [ -f "$APP_ROOT/workbuddy-checkin/app.py" ]; then
  APP_ROOT="$APP_ROOT/workbuddy-checkin"
fi
if [ ! -f "$APP_ROOT/app.py" ]; then
  # osascript 弹窗提示「找不到 app.py」并退出
fi
```

因此 **`.app` 放在 `~/开发台/` 根目录或 `~/开发台/workbuddy-checkin/` 内都能打开**。日志 `launcher.log` 会写到最终定位到的项目目录里。

---

## 五、数据来源：接口与鉴权链路

### 5.1 签到相关端点

| 平台 | 默认域名 | 查状态 | 领取 | 续期 | 额外接口 |
|---|---|---|---|---|---|
| WorkBuddy | `www.codebuddy.cn` | POST `/v2/billing/meter/checkin-activity-status`（失败回退 `/v2/billing/meter/checkin-status`） | POST `/v2/billing/meter/daily-checkin` | POST `/v2/plugin/auth/token/refresh` | — |
| WorkBuddy AI | `www.workbuddy.ai` | POST `/billing/meter/checkin-activity-status`（**无 `/v2`**，只接受 POST） | POST `/v2/billing/meter/daily-checkin` | POST `/v2/plugin/auth/token/refresh` | POST `/v2/chat/completions`（保活）、`/billing/meter/get-user-resource-summary`（可选查总积分） |
| Trae | `api.trae.cn` | POST `/trae/api/v2/ug/checkin_credits/status` | POST `/trae/api/v2/ug/checkin_credits/claim` | 无可用 REST 续期 → 重新解密本机 `storage.json` | — |

Trae 两个接口都必须带固定请求体 `{"req_source": 1}`，空体会被拒成 9074。

### 5.2 登录端点

| 用途 | 端点 |
|---|---|
| 国内版发短信 | POST `https://www.workbuddy.cn/v2/plugin/login/send-sms` |
| 国内版换令牌 | POST `https://www.workbuddy.cn/v2/plugin/login/token` |
| 国际版申请授权会话 | POST `https://www.workbuddy.ai/v2/plugin/auth/state?platform=workbuddy-ai` → `{state, authUrl}` |
| 国际版轮询令牌 | GET `https://www.workbuddy.ai/v2/plugin/auth/token?state=…` → `accessToken` + `refreshToken` |
| 国际版取账号信息 | GET `https://www.workbuddy.ai/v2/plugin/login/account?state=…` → `uid` / `nickname` |

### 5.3 关键请求头

| 头 | 用在 | 说明 |
|---|---|---|
| `Authorization: Bearer <AT>` | 国内版 / 国际版 | 标准 JWT |
| `Authorization: Cloud-IDE-JWT <AT>` | Trae | 不是 Bearer，写错直接 401 |
| `X-User-Id` / `X-Enterprise-Id` / `X-Tenant-Id` / `X-Domain` | 国内版 | 有值才发，`domain` 决定网关路由 |
| `X-IDE-Type: WorkBuddy`、`X-IDE-Name: WorkBuddy AI`、`X-Product`、`X-IDE-Version`、`X-Domain: www.workbuddy.ai` | 国际版 | 客户端指纹，缺了会被网关拒 |
| `X-Refresh-Token: <RT>` + `X-Auth-Refresh-Source: plugin` | 国际版续期 | RT 放在专用头里，**不是**塞进 `Authorization` |
| `x-device-id` | Trae | 十进制真实设备号；只发小写一个，同时发大小写会被风控判为异常客户端 |
| `Accept: text/event-stream` + 一组 `X-Request-ID` / `X-Conversation-ID` / `X-Session-ID` | 国际版保活 | 模拟客户端一次正常对话 |

### 5.4 返回码对照

| 码 | 含义 | 处理 |
|---|---|---|
| `10001` / `41000` / `40901` | 国际版当前没有活动档期（`active=false`） | 正常，不是账号故障；保活照常执行 |
| `11217` | 国际版授权轮询「还在等用户授权」 | 继续每秒轮询，直到超时（默认 300 秒） |
| `401` / `40100` / `1001` / `1002` / `403` | 令牌失效 | 自动 `refresh()`；失败则提示重新登录 |
| `9004` / `9095` | Trae 本设备今日已签 | 视为已完成，写缓存 |
| `9074` | Trae 设备号被拒 / 排队限流 | 必须换成本机客户端注册过的真实设备号 |
| `code != 0` 或 HTTP ≥ 400 | 其它失败 | 记入日志，留待下次定时任务重试 |

### 5.5 登录态互不通用

国内版 JWT 由 `copilot.tencent.com` 体系签发，国际版走 Google / GitHub / X OAuth，两边账号、域名、请求头、积分池都独立。把国内版 AT 填进 `workbuddy_intl` 账号只会被 401；反过来也一样。较新版本的国际版客户端会把本地令牌放进加密信封，所以本项目用官方设备授权现取明文 AT/RT，而不是去解密客户端存储。

---

## 六、获取凭据：三条登录链路

### 6.1 国内版：短信验证码

```bash
cd ~/开发台/workbuddy-checkin
/usr/bin/python3 workbuddy_login.py --append tokens.txt     # 交互式：手机号 → 验证码
/usr/bin/python3 add_account.py --file tokens.txt          # 同步进 accounts.json
```

- 结果按 `手机号:AT:RT` 追加到 `tokens.txt`（0600），终端不打印令牌；也支持 `AT:RT` 两列，自动命名「账号N」。
- `add_account.py` 按 `name` 去重，同名再导入只更新令牌；只接受 `eyJ` 开头的明文 JWT，遇到 `$wbEncrypted` 加密信封会明确报错。
- 图形界面走的是同一套接口，「发送验证码」和「完成登录」两个按钮分两步调用。

### 6.2 国际版：Google 设备授权（多个账号重复执行）

```bash
/usr/bin/python3 workbuddy_intl_login.py --append accounts.json
# 或双击 备用启动器/添加国际版账号.command
```

内部三步：申请 `state` / `authUrl` → 打开浏览器授权页（链接同时打印并尝试复制进剪贴板）→ 每秒轮询令牌，拿到 AT/RT 后再取 `uid` / `nickname`。

**不需要本机客户端。** 实测（2026-11-07 22:38）授权端点返回的 `state` 长 36 字符，`authUrl` 指向 `https://www.workbuddy.ai/login?platform=workbuddy-ai&state=…`；不带 Cookie 匿名 GET 该页返回 HTTP 200，页面内含 Google / OAuth 登录入口。也就是说不用安装 WorkBuddy AI 客户端、不用先在客户端登录、也不用浏览器预先登录 Google；唯一的登录动作发生在官方网页上。授权链接里的 `state` 是一次性会话凭证，不要转发。

- 按 `platform + uid` 去重写入，重复运行可依次添加多个 Google 账号；换账号就在授权页切换，或用无痕窗口。
- 参数：`--no-open`（不自动开浏览器）、`--timeout 600`（延长等待）、`--insecure`（仅在可信网络下排查证书链问题时用）。
- 默认保留 TLS 证书校验；写入后 `accounts.json` 强制 0600，界面和日志都不回显令牌。

### 6.3 Trae：本机客户端登录态只读解密

图形界面点「导入本机 Trae 账号」，或命令行自检：

```bash
/usr/bin/python3 trae_auth.py    # 令牌字段以「<N 字符>」显示，不输出明文
```

`trae_auth.py` 在 `~/Library/Application Support/{Trae CN,TRAE SOLO CN,…}/User/globalStorage/storage.json` 等候选路径里找第一个存在的文件，读出 `iCubeAuthInfo://icube.cloudide`，格式是：

```
base64( 6 字节头 + 32 字节随机 + AES-128-CBC( sha512(明文) || 明文 ) )
密钥 = sha512( sha512(随机) + SALT )，前 16 字节作 key、后 16 字节作 IV
```

本机没有 `cryptography`，所以解密交给系统 `/usr/bin/openssl`，解密后**必须校验 SHA-512**，校验不过就当失败，绝不使用未经验证的明文。取出的字段映射到 `access_token` / `refresh_token` / `uid` / `region`，并从 `iCubeAuthInfo://icube-dc:<数字>` 键读出**真实设备号** `device_id`。全程只读，不改动客户端任何文件。

### 6.4 为什么 Trae 不能「收验证码登录」

这是本项目最容易被误解的一点，结论分三层：

1. **Trae 客户端本身可以用手机号 + 验证码登录**，但那是打开官方授权页 / 内嵌 WebView 的浏览器流程，**没有对外可 POST 的短信登录 REST 接口**。国内版那套 `send-sms → 输入验证码 → /token 换 JWT` 在 iCube / Cloud-IDE 体系里不存在。
2. **认证方式不同**：Trae 用 `Authorization: Cloud-IDE-JWT`，授权要带 `machine_id`、`device_id`、`login_channel` 等一长串设备参数，令牌最终落到客户端本地存储，脚本拿不到标准 Bearer JWT。
3. **就算拿到令牌也签不了**：签到接口强校验 `x-device-id`，必须是这台客户端注册过的十进制真实设备号。纯网页 / 短信登录产生不了它，请求会被拒成 `9074`。续期同理——要么 ECDSA 设备证明，要么靠客户端自己轮换，所以 `Trae.refresh()` 的实现是「重新解密一次 `storage.json` 拿最新令牌」。

所以准确说法是：**不能用 WorkBuddy 那种纯接口收集验证码的方式登录 Trae**，不是「Trae 不支持验证码」。

### 6.5 为什么国际版要「发一个 hello」

国际版把奖励拆成两条互不相干的链：

- `daily-checkin`：按活动档期开放，`active=false` / `code 10001` 时没有可领的东西；
- **每日活跃奖励**：Free 约 30 / Pro 约 50 积分，条件是当天在客户端至少发起一次对话，**次日发放**。

因此 v1.1 增加 `keepalive()`：用配置白名单里的 0.00x 限免模型，以 `stream=True`、`max_tokens=16` 发一条 `hello`，只认 HTTP 200 就算当天活跃。关键约束：

- **只试白名单，绝不自动降级到计费模型**；白名单为空直接失败；
- 逐个试到第一个 200 为止，返回实际用成功的模型名写进缓存；
- 可选 `intl_verify_no_charge: true`：保活前后各查一次总积分，若下降就在日志里告警（余额查询失败不影响签到结果）；
- 保活每天必跑一次，**即使活动没开、奖励已领过**，失败留到下次定时任务重试。

---

## 七、从零构建与部署

### 7.1 环境要求

| 项 | 要求 | 备注 |
|---|---|---|
| macOS | 10.13+ | `Info.plist` 里 `LSMinimumSystemVersion` 写 10.13 |
| Python | 3.9+，标准库 | 命令行用 `/usr/bin/python3` 即可（本机 3.9.6）；另有 3.13.12 可用 |
| 图形界面 | Tk ≥ 8.6 | 系统自带 Tk 8.5 在深色模式下画不出窗口；`brew install python-tk` 或装 Python 3.11+ |
| openssl | 系统自带 `/usr/bin/openssl` | 仅 Trae 解密需要 |
| 网络 | 能直连三个官方域名 | 强制直连，不走系统代理 |

**本项目没有编译步骤，也没有 DMG**：源码就是交付物，「构建」= 摆放文件 + 设权限 + 造启动器 + 注册定时任务。没有 `pip install`、没有虚拟环境、没有 Xcode。

### 7.2 目录骨架

```
~/开发台/
├── 00-总览/README.md                       ← 开发台索引（约定：一项目一文件夹）
├── WorkBuddy签到.app/                       ← 图形入口壳（也可放进项目文件夹）
│   └── Contents/{Info.plist, MacOS/launcher, Resources/icon.icns}
└── workbuddy-checkin/                      ← 本项目文件夹
    ├── *.py                                ← 7 个模块
    ├── accounts.example.json
    ├── com.workbuddy.daily-checkin.plist.example
    ├── assets/                             ← 图标素材
    ├── 备用启动器/*.command                ← 5 个双击入口
    ├── workbuddy-checkin-开发与构建文档.md  ← 本文件
    └── accounts.json / tokens.txt / .checkin_state.json / *.log   ← 运行产物
```

### 7.3 部署步骤（新机器 / 重建）

假设源码目录已经就位（从备份或版本库拷回来）：

```bash
cd ~/开发台/workbuddy-checkin

# 1) 生成配置：模板 → 实际文件，权限收紧
[ -f accounts.json ] || cp accounts.example.json accounts.json
chmod 600 accounts.json tokens.txt .checkin_state.json 2>/dev/null

# 2) 启动器可执行
chmod +x 备用启动器/*.command

# 3) 语法自检（不联网、不碰账号）
/usr/bin/python3 -m py_compile app.py checkin.py providers.py \
    workbuddy_login.py workbuddy_intl_login.py trae_auth.py add_account.py
/usr/bin/python3 checkin.py --list-platforms       # 应列出 3 个平台
/usr/bin/python3 checkin.py --dry-run              # 只检查配置

# 4) 添加账号（三选一，可重复）
open 备用启动器/添加账号.command                    # 国内版短信
open 备用启动器/添加国际版账号.command             # 国际版 Google 授权
# Trae：打开 .app → 添加账号 → 导入本机 Trae 账号

# 5) 先手动验证积分真的到账
open 备用启动器/一键签到.command

# 6) 最后再启用定时（界面里点「启用定时」最稳，会自动改写 plist 绝对路径）
open 备用启动器/启用定时.command
```

### 7.4 手工构造 `.app`

```bash
APP="$HOME/开发台/WorkBuddy签到.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp ~/开发台/workbuddy-checkin/assets/icon.icns "$APP/Contents/Resources/icon.icns"
# launcher 与 Info.plist 的内容见下面两项；launcher 必须 chmod +x
chmod +x "$APP/Contents/MacOS/launcher"
```

- `Info.plist`：`CFBundleExecutable=launcher`、`CFBundleIdentifier=local.workbuddy.checkin`、`CFBundleIconFile=icon.icns`、`NSHighResolutionCapable=true`、`NSRequiresAquaSystemAppearance=true`（避开深色模式渲染问题）。
- `launcher`：按候选顺序依次探测 `~/.workbuddy/binaries/python/versions/*/bin/python3` → `/opt/homebrew/bin/python3` → `/usr/local/bin/python3` → `/usr/bin/python3`，取第一个 Tk ≥ 8.6 的解释器；定位 `app.py`（见 4.4）；把解释器写进 `launcher.log`；最后 `exec "$PY" "$APP_ROOT/app.py"`。找不到可用 Tk 时用 `osascript` 弹窗提示。

### 7.5 定时任务

模板 `StartCalendarInterval` 为 5 个时刻：09:05 / 12:05 / 15:05 / 18:05 / 21:05，`RunAtLoad=true`，标准输出/错误分别写 `checkin.log` / `checkin.err`，解释器固定 `/usr/bin/python3`。

- **推荐**用界面「启用定时」或 `备用启动器/启用定时.command`：它们会把 `ProgramArguments[1]`、日志路径改写成当前机器的绝对路径后再写入 `~/Library/LaunchAgents/`。
- 手工 `cp` 模板前必须改掉里面写死的 `/Users/<用户名>/开发台/...` 路径，否则换机器不生效。

```bash
launchctl list | grep com.workbuddy.daily-checkin          # 看是否已注册
launchctl bootout gui/$(id -u)/com.workbuddy.daily-checkin # 停用
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.workbuddy.daily-checkin.plist
```

### 7.6 升级与卸载

- **升级**：替换 7 个 `.py` 文件即可；**保留** `accounts.json` / `tokens.txt` / `.checkin_state.json` 与日志。改过 plist 的话重新点一次「停用定时 → 启用定时」。
- **卸载**：先 `launchctl bootout gui/$(id -u)/com.workbuddy.daily-checkin`，删 `~/Library/LaunchAgents/com.workbuddy.daily-checkin.plist`，再移走 `.app` 和项目文件夹。云端账号不受影响；界面里的「删除选中账号」也只移除本地配置。

### 7.7 打包 DMG（`WorkBuddy签到-1.1.dmg`）

用 `hdiutil` 从暂存目录生成 UDZO 只读压缩镜像，卷名 `WorkBuddy 签到`：

```bash
hdiutil create -volname "WorkBuddy 签到" -srcfolder "$STAGE" -ov \
        -format UDRW -fs HFS+ /tmp/wb-rw.dmg
hdiutil convert /tmp/wb-rw.dmg -format UDZO -imagekey zlib-level=9 \
        -o ~/开发台/workbuddy-checkin/WorkBuddy签到-1.1.dmg
```

卷内根目录三个条目，**必须整体拖到同一个文件夹**，保持 `.app` 与 `workbuddy-checkin/` 同级（4.4 的 launcher 兼容逻辑正是为此）：

```
README.md                  ← 与 workbuddy-checkin/README.md 同一份
WorkBuddy签到.app           ← 启动器壳
workbuddy-checkin/         ← 完整项目：脚本、模板、启动器、assets、本文档
```

这不是标准「拖进 Applications」的安装包：`.app` 不含业务代码，配置文件也要写在项目目录里，所以单独拖 `.app` 会打不开。DMG 的定位是**整机备份 / 换机迁移**。

安全红线：打包时排除 `accounts.json`、`tokens.txt`、`.checkin_state.json`、`*.log`、`__pycache__`、`.DS_Store`；`accounts.example.json` 可以进包。生成后应只读挂载并扫描，确认镜像里没有 `eyJ` 开头的令牌、真实手机号或邮箱。

---

## 八、配置、日志与数据文件

### 8.1 `accounts.json` 顶层键

| 键 | 默认 | 说明 |
|---|---|---|
| `base_url` | `https://www.codebuddy.cn` | **仅对国内版生效**的历史配置；`base_url_for()` 会阻止它套到国际版 / Trae |
| `start_jitter_seconds` | `180` | 启动随机等待上限（秒） |
| `account_gap_min` / `account_gap_max` | `5` / `10` | 账号之间的随机间隔（秒） |
| `intl_keepalive_models` | `["deepseek-v4.1-flash","hy3","hy4-preview","hy4-preview-f"]` | 0.00x 限免模型白名单，可写逗号分隔字符串；**名单会随官方活动变化，需人工更新** |
| `intl_keepalive_message` | `"hello"` | 保活发的文本，最长 200 字 |
| `intl_verify_no_charge` | `false` | 保活前后对比总积分，掉分则告警 |
| `accounts` | `[]` | 账号数组 |

账号级也可以用 `keepalive_models` / `keepalive_message` 覆盖全局配置。

### 8.2 账号字段

| 字段 | 国内版 | 国际版 | Trae | 说明 |
|---|---|---|---|---|
| `platform` | `workbuddy`（可省略） | `workbuddy_intl` | `trae` | 决定用哪个 provider |
| `name` | ✅ | ✅ | ✅ | 显示名，也是状态缓存 key 的一部分；改名会重置当日记录 |
| `access_token` | ✅ | ✅ | ✅ | `eyJ` 开头明文 JWT |
| `refresh_token` | ✅ | ✅ | 可选 | 自动续期用 |
| `uid` | 可选 | ✅ | 可选 | 国际版按 `platform + uid` 去重 |
| `enterprise_id` / `domain` | 可选 | — | — | 企业账号才需要 |
| `device_id` | — | — | ✅ | 十进制真实设备号，缺了必被拒 9074 |
| `region` | — | — | `CN` | `X-User-Region` |
| `base_url` | 可选 | 可选 | 可选 | 账号级覆盖优先于顶层与 provider 默认值 |
| `source` | — | `oauth` | `local` | 后者配合 `storage_path` 供 `refresh()` 重新解密 |

### 8.3 文件权限与日志

| 文件 | 权限 | 内容 |
|---|---|---|
| `accounts.json` | 0600 | AT/RT 明文，等同于密码 |
| `tokens.txt` | 0600 | 短信登录产出的 `手机号:AT:RT` 行 |
| `.checkin_state.json` | 0600 | 当天进度，跨天自动失效 |
| `checkin.log` / `checkin.err` | 0644 | launchd 的标准输出/错误 |
| `launcher.log` | 0644 | 每次启动记录所选 Python 解释器 |

写入一律「写 `.tmp` → `chmod 600` → `os.replace()`」原子替换，避免半截文件。日志里不打印令牌。

### 8.4 状态文件结构（脱敏示例）

```json
{
  "date": "2026-11-07",
  "done": {
    "workbuddy:主号": { "credit": null, "streak": 14, "platform": "workbuddy", "at": "11:57:30" },
    "workbuddy_intl:GoogleA": {
      "credit": 30, "platform": "workbuddy_intl", "note": "签到成功 +30 积分",
      "keepalive": true, "keepalive_model": "hy3", "at": "09:05:12"
    }
  }
}
```

国际版记录里的 `keepalive` 与 `keepalive_model` 是 v1.1 新增的第二层标记；`mark_done()` 用合并语义，签到与保活两次写入不会互相抹掉。

---

## 九、命令行模式

### 9.1 `checkin.py`

| 参数 | 作用 |
|---|---|
| `--config PATH` | 指定配置文件，默认同目录 `accounts.json` |
| `--dry-run` | 只检查配置并列出每个账号状态，**不联网、不签到、不写缓存** |
| `--no-start-jitter` | 跳过启动随机等待，保留账号间隔（手动运行／一键签到用） |
| `--no-jitter` | 启动等待与账号间隔全关（测试用） |
| `--force` | 忽略当天缓存，强制重新检查与保活 |
| `--list-platforms` | 列出已注册的平台与默认域名 |

退出码：`0` 全部成功、`1` 有账号失败、`2` 配置缺失/为空/读不出来。

### 9.2 常用命令

```bash
/usr/bin/python3 checkin.py --list-platforms
/usr/bin/python3 checkin.py --dry-run
/usr/bin/python3 checkin.py --no-start-jitter          # 等同「一键签到.command」
/usr/bin/python3 checkin.py --force --no-jitter        # 重跑当天全部环节

/usr/bin/python3 workbuddy_login.py --append tokens.txt
/usr/bin/python3 workbuddy_login.py 13800000000 123456 --append tokens.txt
/usr/bin/python3 add_account.py --file tokens.txt --dry-run
/usr/bin/python3 workbuddy_intl_login.py --no-open --timeout 600
/usr/bin/python3 trae_auth.py                         # 脱敏自检本机 Trae 登录态
```

---

## 十、验证与测试

### 10.1 离线自检清单（不联网、不碰真实账号）

1. `py_compile` 全部 7 个模块；
2. `checkin.py --list-platforms` 应输出 3 个平台及各自默认域名；
3. `checkin.py --dry-run` 逐个账号报告「已配置令牌 / 缺少 access_token / 今日已完成」；
4. 配置模板 `accounts.example.json` 能被 `json.load` 解析，三种平台字段齐全；
5. `base_url_for()`：未写 `base_url` 的国际版账号必须用 `www.workbuddy.ai`，Trae 用 `api.trae.cn`，不能被顶层国内域名带偏；
6. 离线 mock 覆盖：免费模型链逐个试到 200、白名单为空时拒绝降级、401 触发续期、`active=false` 仍执行保活、两层缓存的短路与重试、扣分告警、授权账号按 uid 去重写入且文件 0600。

### 10.2 本次实测（2026-11-07）

| 项目 | 结果 |
|---|---|
| 语法编译 | `/usr/bin/python3` 3.9.6 与默认 `python3` 3.13.12 均通过 |
| `--list-platforms` / `--dry-run` | 正常输出，未联网 |
| 离线断言 | 9 组全部通过（免费模型链、只试白名单、活动未开仍保活、双层缓存、扣分告警等） |
| 国际站直连 | `POST /v2/plugin/auth/state?platform=workbuddy-ai` 返回 200，含有效 `state` / `authUrl` |
| 授权登录页匿名访问 | 22:38 实测 `www.workbuddy.ai/login?platform=workbuddy-ai&state=…` 返回 HTTP 200，页面含 Google / OAuth 登录入口；**无需本机客户端、无需预登录** |
| 国际版端到端 | 22:41–22:42 用 3 个 Google 账号完成设备授权，3 个账号当天保活全部成功（`deepseek-v4.1-flash` 返回 200），状态记录 `keepalive: true`；均提示「当前无进行中的签到活动」（`active=false`，正常） |
| 当前账号规模 | 7 个：3 国内版 + 1 Trae + 3 国际版 |
| `accounts.json` 写配置 | 前后断言原有 4 个账号的平台与令牌长度完全未变，权限 0600 |
| launchd 实际运行 | `checkin.log` 里 16:33 / 18:05 / 21:05 三次「今日 N 个账号均已签到（本地记录），零请求退出」 |
| `.app` 启动器路径 | 用临时 bundle 端到端验证：`.app` 在项目文件夹的上一层时也能定位到 `app.py`，`launcher.log` 落在项目目录 |

### 10.3 端到端验收（2026-11-07 22:42 已完成）

1. ✅ 3 个 Google 账号通过浏览器设备授权添加成功，`accounts.json` 出现 3 段 `workbuddy_intl`，AT 均为 `eyJ` 开头的 JWT、含 RT 与 uid，权限 0600；
2. ✅ 跑签到后 3 个账号均保活成功，`.checkin_state.json` 记录 `keepalive: true`、`keepalive_model: deepseek-v4.1-flash`；
3. ✅ 无活动档期时保活照常执行，验证了两层缓存编排；
4. ⏳ 仍待观察：次日活跃奖励是否到账；以及限免是否真的 0 积分（当前 `intl_verify_no_charge=false`，建议打开观察几天，见 6.5 / 12.1）。

上述是用户本人账号的实际操作结果；自动化脚本与离线 mock 无法替代真实授权这一步。

---

## 十一、故障排查手册

### 双击 `.app` 没有窗口

先看项目目录的 `launcher.log` 有没有新增解释器记录。没有 → 启动器没走到 `exec`（v1.1 已兼容 `.app` 放在开发台根目录或项目文件夹内，两种情况都会找 `app.py`；仍找不到会弹窗）；有 → 多半是 Tk 版本问题，见下一条。也可以直接用 `备用启动器/控制台-命令行备用.command` 在终端里看报错。

### 窗口一片空白 / 文字看不见

系统自带 Tk 8.5 在 macOS 深色模式下的已知问题。装 `brew install python-tk` 或用 Python 3.11+；`app.py` 已强制 `clam` 主题 + 显式浅色配色，正常情况下不会再受系统外观影响。

### Trae 报 9074「设备号被拒或排队限流」

`device_id` 不是这台客户端注册过的真实十进制设备号。用界面重新「导入本机 Trae 账号」，确认 `trae_auth.py` 输出里有 `device_id`；同时检查请求体是 `{"req_source": 1}`、`x-device-id` 只发了小写一个头。

### 国际版提示「当前无进行中的签到活动」

`active=false` / `code 10001` 表示没有活动档期，**不是账号坏了**。日志会紧跟着执行保活，这是设计行为。

### 保活失败：「已试模型：…」

白名单里的模型都拿不到 200。常见原因是限免活动结束、模型改名或该账号无权限。到客户端模型选择器里确认哪些还是 0.00x，更新 `intl_keepalive_models`；**不要为了跑通而塞计费模型名**。脚本不会自动降级。

### 日志出现「保活后总积分下降 …」

某个模型已不再限免。立刻把它从 `intl_keepalive_models` 移除，并保持 `intl_verify_no_charge: true` 观察几天。

### 401 / 令牌失效 / 续期失败

国内版与国际版都会先自动 `refresh()`；仍失败就重新登录取令牌（国内版短信、国际版 Google 授权）。Trae 没有 REST 续期，只能重新导入本机客户端登录态。

### 定时任务不跑

`launchctl list | grep com.workbuddy.daily-checkin` 看是否注册；检查 plist 里 `ProgramArguments[1]` 的 `checkin.py` 绝对路径是否存在；看 `checkin.err`；改完执行 `bootout` 再 `bootstrap`。界面「启用定时」会自动改写路径，比手工 `cp` 模板可靠。

### 「今日 N 个账号均已完成（本地记录），零请求退出」

这是**成功**，说明当天缓存命中，没有发出任何网络请求。想强制重跑加 `--force`。

### 感觉「卡住不动」

启动随机等待默认最长 180 秒、账号间隔 5–10 秒。手动运行用 `备用启动器/一键签到.command`（已带 `--no-start-jitter`），测试可加 `--no-jitter`。

### 点「Google 授权登录」后浏览器没弹出 / 一直等待授权

授权链接会打印到界面状态栏并复制进剪贴板，可直接粘贴到浏览器；也可用 `备用启动器/添加国际版账号.command`（终端里会打印链接），或 `workbuddy_intl_login.py --no-open --timeout 600` 手动打开并延长等待。默认轮询 300 秒，超时就重新发起一次授权。此流程不需要本机客户端，若网页提示要先在客户端登录，说明官方登录页流程有变，请检查 `authUrl` 是否仍指向 `www.workbuddy.ai/login`。

### 证书校验失败

企业代理 / 中间人证书会拦 HTTPS。登录脚本提供 `--insecure`，但**只在确认网络可信时临时使用**，不要默认关掉校验。签到主链路 `providers.py` 没有这个开关。

---

## 十二、已知限制与风险

1. **限免模型名单会过期**：默认白名单来自 2026-10-28 的实测，宣传限免期写到 10/31；今天已 11/7，官方没有公开的模型倍率接口，脚本无法自动发现哪些仍是 0.00x，只能人工在客户端确认后更新配置。2026-11-07 22:42 实测链首 `deepseek-v4.1-flash` 仍返回 HTTP 200，但 200 只说明请求被接受，**不代表确实 0 积分**，需靠 `intl_verify_no_charge` 或次日余额确认。这是国际版保活最大的不确定项。
2. **活跃奖励次日发放**：跑完保活当天不会立刻看到 30/50 积分到账，别误判为失败。
3. **令牌明文落盘**：`accounts.json` / `tokens.txt` 是 0600 明文 JWT，本机其它进程以当前用户身份仍可读；不要放进 iCloud/网盘同步目录，不要提交仓库，不要外传。
4. **Trae 强依赖本机客户端**：令牌与设备号都来自 `storage.json`，客户端升级、重装、退出登录后需要重新导入；客户端更换加密格式会导致解密失败（`trae_auth.py` 会报「未知加密头」）。
5. **多账号合规**：多账号请留意各平台服务条款，别批量注册 / 刷号；本项目只面向用户本人已有账号的 convenience 自动化。
6. **接口是非公开的内部端点**：路径、请求头、返回码都可能随客户端版本变化，`providers.py` 里已集中处理，升级时优先改这里。
7. **不做 DMG、不做签名**：依赖本机凭据与本机 Trae，不适合分发；`.app` 只是启动器壳，未做代码签名，首次打开如被 Gatekeeper 拦，用右键「打开」或清隔离属性。
8. **`base_url` 历史字段**：顶层 `base_url` 只对国内版生效，别用它给国际版 / Trae 指定域名；账号级 `base_url` 优先级最高。

---

## 十三、附录：命令速查与版本记录

### 命令速查

```bash
# —— 日常 ——
open ~/开发台/WorkBuddy签到.app
open ~/开发台/workbuddy-checkin/备用启动器/一键签到.command
open ~/开发台/workbuddy-checkin/备用启动器/添加国际版账号.command

# —— 自检 ——
cd ~/开发台/workbuddy-checkin
/usr/bin/python3 -m py_compile *.py
/usr/bin/python3 checkin.py --list-platforms
/usr/bin/python3 checkin.py --dry-run
/usr/bin/python3 checkin.py --no-start-jitter

# —— 账号 ——
/usr/bin/python3 workbuddy_login.py --append tokens.txt
/usr/bin/python3 add_account.py --file tokens.txt
/usr/bin/python3 workbuddy_intl_login.py --append accounts.json
/usr/bin/python3 trae_auth.py

# —— 定时 ——
launchctl list | grep com.workbuddy.daily-checkin
launchctl bootout gui/$(id -u)/com.workbuddy.daily-checkin
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.workbuddy.daily-checkin.plist

# —— 日志与权限 ——
tail -n 40 checkin.log checkin.err
ls -l accounts.json tokens.txt .checkin_state.json   # 应均为 -rw-------
```

### 版本记录

| 版本 | 时间 | 内容 |
|---|---|---|
| 1.0 | 2026-11-07 11:11–11:58 | 国内版短信登录 + Trae 本地登录态导入、Tk 图形界面、provider 分层、幂等缓存、launchd 每天 5 次、5 个备用启动器、图标与 `.app` 壳；当晚 21:57 追加第 3 个国内版账号 |
| 1.1 | 2026-11-07 22:00–22:45 | 新增国际版 `workbuddy_intl`：设备授权登录、`daily-checkin`、免费模型 `hello` 保活、扣分校验、双层缓存与失败重试；修复顶层 `base_url` 误套到国际版 / Trae；`.app` 启动器兼容两种摆放位置；补配置模板、启动器与本文档。22:38 验证授权登录页可匿名打开（**无需本机客户端**）；22:41–22:42 用户用 3 个 Google 账号端到端跑通，保活全部成功；22:45 补 `README.md` 与 `WorkBuddy签到-1.1.dmg` |

---

*本文档随项目源码一同保存在 `~/开发台/workbuddy-checkin/`，不涉及任何真实账号凭据。接口细节以代码为准，官方调整时请同步更新本文与 `providers.py`。*

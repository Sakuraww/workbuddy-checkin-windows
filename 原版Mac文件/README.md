# WorkBuddy 每日签到 · README

> 版本 **1.1** ｜ 最后更新 **2026-11-07 22:45**
> 适用：macOS 10.13+ ｜ Python 3.9+（仅标准库）｜ 零第三方依赖
> 完整技术文档： [`workbuddy-checkin-开发与构建文档.md`](workbuddy-checkin/workbuddy-checkin-开发与构建文档.md)

一个跑在本机的每日签到助手，把多个平台、多个账号的登录态集中管理，每天自动查状态、领奖励、失败补签。纯标准库实现，不上传任何数据，令牌只写本机 `accounts.json`（权限 0600）。

| 平台 | 站点 | 添加账号需要什么 | 奖励 |
|---|---|---|---|
| WorkBuddy 国内版 | `www.codebuddy.cn` | 手机号收一条官方短信验证码 | 每日签到（连签奖励随签到一并发放） |
| **WorkBuddy AI 国际版** | `www.workbuddy.ai` | **浏览器打开官方登录页，用 Google / GitHub / X 授权** | 按档期的 `daily-checkin` + 每日活跃奖励（Free ≈30 / Pro ≈50 积分，**次日发放**） |
| Trae CN | `api.trae.cn` | 本机 Trae 客户端已登录，读取其 `storage.json` | 每日签到 + 额外积分 |

---

## 最新状态（2026-11-07 22:42 实测）

- 当前配置 **7 个账号**：3 个国内版 + 1 个 Trae + **3 个国际版 Google 账号**。
- **国际版已端到端跑通，且不需要先在本机登录 WorkBuddy AI 客户端**。脚本走官方网页设备授权：`POST /v2/plugin/auth/state?platform=workbuddy-ai` 拿到 `https://www.workbuddy.ai/login?platform=...&state=...`，浏览器匿名打开即返回 200 并出现 Google 登录入口；登录授权后轮询取 AT/RT 写入配置。全程不读取本机客户端或浏览器数据。
- 3 个国际版账号当天**保活全部成功**，用 `deepseek-v4.1-flash` 发出一次 `hello`（0 积分限免模型，当天仍返回 HTTP 200），状态文件里均记录 `keepalive: true`。
- 3 个账号都提示「当前无进行中的签到活动」（`active=false` / `code 10001`）：这是**没有活动档期，不是账号故障**，保活照常执行；活跃奖励次日发放。
- 需要本机客户端登录态的**只有 Trae**：它的签到接口强校验 `x-device-id`，设备号只能从客户端 `storage.json` 解密取得，所以没法用短信或纯网页登录代替。

---

## 快速开始

> ⚠️ **从 DMG 安装时请把整个内容一起拖到同一个文件夹**（例如 `~/开发台/`），保持 `WorkBuddy签到.app` 与 `workbuddy-checkin/` **同级**。`.app` 只是启动器壳，实际代码和配置都在 `workbuddy-checkin/` 里，只单独拖 `.app` 会打不开。

1. 双击 **`WorkBuddy签到.app`**（或 `workbuddy-checkin/备用启动器/控制台-命令行备用.command`）。
2. 「添加账号」→ 选平台：
   - 国内版：手机号 → 发送验证码 → 完成登录；
   - **国际版：点「Google 授权登录」→ 在浏览器里用 Google 账号登录授权**。多个账号重复这一步，在授权页切换账号或用无痕窗口；不需要装客户端、不需要预先登录；
   - Trae：点「导入本机 Trae 账号」，只读解密客户端登录态。
3. 点「立即签到」确认日志正常（国际版应出现 `保活成功：xxx 模型收到「hello」（0 积分）`），再点「启用定时」。定时任务每天 09:05 / 12:05 / 15:05 / 18:05 / 21:05 检查，已完成的账号零请求跳过，失败的自动补跑。

命令行等价操作：

```bash
cd workbuddy-checkin
/usr/bin/python3 checkin.py --list-platforms     # 应列出 3 个平台
/usr/bin/python3 checkin.py --dry-run            # 只检查配置，不联网
/usr/bin/python3 checkin.py --no-start-jitter     # 立即签到
/usr/bin/python3 workbuddy_intl_login.py --append accounts.json   # 添加国际版账号
```

---

## 国际版「发 hello」是怎么回事

国际版把奖励拆成两条独立的链：**按档期开放的签到领取**，以及**当天至少有一次模型调用、次日发放的活跃奖励**。所以 v1.1 每天必跑一次保活，即使活动没开或奖励已领过：

- 只调用 `accounts.json` 里 `intl_keepalive_models` 白名单中的 0.00x 限免模型（默认链首 `deepseek-v4.1-flash`），`stream=True`、`max_tokens=16`，只认 HTTP 200；**绝不自动降级到计费模型**。
- 限免是官方限时活动、名单会变，可在客户端模型选择器确认 0.00x 后更新该列表；把 `intl_verify_no_charge` 设为 `true` 可在保活前后对比总积分，掉分就告警。
- 消息文本可用 `intl_keepalive_message` 改；保活失败会留到下次定时任务重试，不算签到失败。

---

## 这个 DMG 里有什么

| 条目 | 说明 |
|---|---|
| `README.md` | 本文件（与 `workbuddy-checkin/README.md` 是同一份） |
| `WorkBuddy签到.app` | 图形界面启动器壳，自动挑选 Tk ≥ 8.6 的 Python |
| `workbuddy-checkin/` | 完整项目：7 个 Python 模块、配置模板、launchd 模板、5 个双击启动器、图标素材、完整开发与构建文档 |

**DMG 里不含任何真实账号数据**：`accounts.json`、`tokens.txt`、`.checkin_state.json`、日志文件、`__pycache__` 全部排除。首次使用复制 `accounts.example.json` 为 `accounts.json` 后添加自己的账号（图形界面会自动创建）。

---

## 注意事项

- `accounts.json` / `tokens.txt` 等同账号密码，权限 0600，不要提交仓库、同步网盘或外传；日志和界面都不回显令牌。
- 系统自带 Tk 8.5 在 macOS 深色模式下画不出窗口，`.app` 会自动找 Tk ≥ 8.6 的解释器；找不到时可用「控制台-命令行备用.command」看报错，或 `brew install python-tk`。
- 多账号请遵守各平台服务条款，本项目只面向本人已有账号的日常自动化。
- 接口、排障、配置字段、版本记录的完整说明见 [`workbuddy-checkin-开发与构建文档.md`](workbuddy-checkin/workbuddy-checkin-开发与构建文档.md)。

# 04 · 认证链与重放

> 涉及运营商认证机制。本仓库只做“抓包留证 + 重放自己账号的抓包参数”，不提供破解、伪造或计算认证令牌的工具，也不鼓励绕过订购关系使用服务。请仅用于自有合法账号、自有设备的调试与备份。

## 1. 抓包中观察到的认证链

以某省电信系 IPTV（华为 EC 系列机顶盒，CTC/SmartEPG 体系）为例，认证链分为下面几步
（主机名/IP 用示例占位，端口与路径以你自己的抓包为准）：

| 步骤 | 请求 | 响应要点 |
|---|---|---|
| ① EDS 调度 | `GET http://<eds-host>:8082/EDS/jsp/AuthenticationURL?UserID=<uid>&Action=Login` | 302 到本次会话的 EPG 节点 `<epg-node>:33200` |
| ② 取令牌 | `POST http://<epg-node>:33200/EPG/jsp/authLoginHWCTC.jsp`（表单 `UserID`、`VIP`） | 页面里给出 `EncryptToken`、`userToken`、`UserStatus`，并下发 `JSESSIONID` Cookie |
| ③ 设备认证 | `POST /EPG/jsp/ValidAuthenticationHWCTC.jsp`（见下） | `isSucessed = true`，返回本次会话的 `UserToken`，维持同一 Cookie 会话 |
| ④ 频道表 | `POST /EPG/jsp/getchannellistHWCTC.jsp`（`UserToken` + `tempKey` + `stbid` + …） | 返回包含 `ChannelCount` 与大量 `Authentication.CTCSetConfig('Channel','...')` 的页面 |

### ③ 表单关键字段

| 字段 | 说明 |
|---|---|
| `UserID` | 账号标识；注意抓包中此请求里的 `UserID` 是**二次 URL 编码**的（`@` 变成 `%2540`），而 ④ 里只编码一次（`%40`） |
| `Authenticator` | 256 个十六进制字符（128 字节）。由机顶盒固件内置函数（`CTCGetAuthInfo(EncryptToken)`）计算，并非前端 JS 可算出；本仓库直接重放抓包值 |
| `STBType` / `STBVersion` / `SoftwareVersion` | 机顶盒型号与固件版本，与设备绑定 |
| `STBID` | 32 位十六进制设备 ID |
| `mac` | 机顶盒 MAC（URL 编码后发送） |
| `templateName` / `areaId` / `UserField` / `conntype` / `userGroupId` | 平台模板与区域参数 |
| `userToken` | 来自 ② 的 `userToken`（注意与 ③ 响应返回的 `UserToken` 不是同一个值） |

### ④ 表单关键字段

| 字段 | 说明 |
|---|---|
| `UserToken` | **③ 的响应**里给出的会话令牌 |
| `tempKey` | 32 个十六进制字符，来自机顶盒 `Authentication.CTCGetConfig('identityEncode')`（同一设备基本不变） |
| `stbid` | STBID 的后 6 位（示例环境为纯数字后缀，以你的抓包为准） |

另外两条实测结论：

- ④ 必须带同一会话的 Cookie（`JSESSIONID`），否则返回 `resignon` 登录页或 0 字节响应；
- 不先做 ③ 直接请求节目单接口，也会拿到 `resignon`。

## 2. 参数文件（本地私有）

`config/stb-auth-params.json`（示例见 `config/stb-auth-params.example.json`，**真实文件已被 `.gitignore` 忽略**）：

```json
{
  "captured_at": "1970-01-01T00:00:00+08:00",
  "epg": { "eds": "198.51.100.10:8082", "node": "203.0.113.20:33200" },
  "form": {
    "UserID": "<uid>", "Authenticator": "<256 hex>", "STBType": "<model>", "STBVersion": "<ver>",
    "SoftwareVersion": "<ver>", "STBID": "<32 hex>", "stbid": "<last 6>", "areaId": "<id>",
    "templateName": "<tpl>", "mac": "<AA:BB:CC:DD:EE:FF>", "conntype": "4",
    "userToken": "<from authLogin>", "userGroupId": "1", "UserField": "2", "Lang": "1", "SupportHD": "1"
  },
  "tempKey": "<32 hex>"
}
```

这些都是**凭据级**数据：不要提交、不要截图外传；泄露后同账号其它重放者可以冒用你的会话身份。

## 3. 重放原理与约束

`scripts/replay/refetch-channel-list.py` 与 `refetch-epg.py` 做同一件事的前半段：

1. 在路由器上加临时规则：`ip rule add to <epg.node IP> lookup <ITV_TABLE> priority <EPG_RULE_PRIO>`；
   - EPG 节点在 ITV 专网内；表 `100` 的默认路由由 `itv` 接口写入；
   - 规则用 `trap ... EXIT` 保证退出时删除；脚本每次只操作单个 `/32` 或主机规则。
2. 在路由器上用 `wget` 带 cookie jar 完成 ③，再按目的发 ④ 或 EPG 接口请求；
3. PC 端通过 SSH 以 gzip/base64 拉回结果并解析。

关键限制（实测）：

| 限制 | 现象 | 说明/对策 |
|---|---|---|
| **令牌有效期未知** | 抓包后 1–2 小时内重放仍成功（跨一次路由器重启也成功）；更久未验证 | 一旦失败会返回 `FAIL_AUTH`/`resignon`；需要重新抓包更新参数 |
| **认证参数与会话绑定** | `UserToken`/`JSESSIONID` 是会话级 | 每次重放先重新做 ③ 拿新 `UserToken`；不要复用旧 `UserToken` |
| **EPG 节点会漂移** | 同一账号不同会话被分到不同网段的节点 | 先看抓包里 302 的落地节点或 `valid` 请求落点；失败时试另一个候选节点 |
| **同一光猫 iTV 口只认机顶盒身份** | 换 MAC/换客户端再拨 IPoE 无响应；静态 IP 也无法与平台通信 | 重放必须走已配置好的 `itv` 接口（克隆机顶盒身份），无法另开第二个终端 |
| **节点规则优先级** | 用了错误的 priority 或 table，可能拦截其它流量 | 规则只针对 EPG 节点地址，且用完即删；`capture-ctl status` 可检查规则 |

## 4. 令牌过期后怎么办（重新抓包）

1. 按 `docs/02-capture-workflow.md` 进入抓包模式，机顶盒断电重启，等它进入首页/直播列表；
2. `pull` + `parse-http`，找到 ③ 的 POST（`ValidAuthenticationHWCTC.jsp`）与 ④ 的 POST（`getchannellistHWCTC.jsp`）；
3. 从 ③ 请求体抄 `Authenticator`/`STBType`/`STBVersion`/`SoftwareVersion`/`STBID`/`areaId`/`templateName`/`mac`/`userToken` 等，
   从 ④ 请求体抄 `tempKey` 与 `stbid`；从请求行/响应 302 的 Location 抄 `epg.node`；
4. 写回 `config/stb-auth-params.json`，重跑重放脚本验证（先 `--limit` 冒烟）。

## 5. 合规提醒

- 只对自己的账号/设备抓包与重放；不要分享参数文件；
- 重放频率保持人工/低频（例如按需刷新），不要做高频轮询，避免给平台造成压力或触发风控；
- 不要把频道表、节目单原始数据公开发布（见 `docs/07-redaction-and-compliance.md`）。

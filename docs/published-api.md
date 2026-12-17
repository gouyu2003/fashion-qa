# 已发布系统 API 接入说明

管理员在「我的系统」中选择系统和已发布版本，打开「API 服务」。为每个业务应用创建独立密钥，复制调用地址和密钥。密钥完整值只展示一次，遗失后创建新密钥并吊销旧密钥。

## 发送第一条问题

使用 `POST /api/v1/published/{system_id}/chat`，请求头为 `Authorization: Bearer <API Key>` 和 `Content-Type: application/json`。调用端无需平台登录态、CSRF 或模型供应商密钥。

请从企业后端调用，密钥保存在后端环境变量或密钥管理服务中。业务后端根据登录账号确定 `user_id`，并校验业务用户的资料访问权限。任何持有这把密钥的程序都能访问该版本允许检索的资料，且可以自行指定用户标识。

下面的 PowerShell 示例假设已设置调用端环境变量 `FQA_API_KEY`，并已将地址中的 `sys_example` 换为实际系统 ID。示例会向系统发送两轮问题，启用真实模型时可能产生费用。

```powershell
$url = 'http://127.0.0.1:8100/api/v1/published/sys_example/chat'
$headers = @{ Authorization = "Bearer $env:FQA_API_KEY" }
function Invoke-PublishedQuestion($Payload) {
    $body = [Text.Encoding]::UTF8.GetBytes(($Payload | ConvertTo-Json))
    Invoke-RestMethod -Uri $url -Method Post -Headers $headers -ContentType 'application/json; charset=utf-8' -Body $body
}

$first = @{
    user_id = 'employee_001'
    request_id = [guid]::NewGuid().ToString()
    question = 'MF-301783 的成分是什么？'
    stream = $false
    web_search = $false
}
$answer = Invoke-PublishedQuestion $first
$answer.answer
$answer.sources

$next = @{
    user_id = $first.user_id
    request_id = [guid]::NewGuid().ToString()
    conversation_id = $answer.conversation_id
    question = '它的克重呢？'
    stream = $false
    web_search = $false
}
Invoke-PublishedQuestion $next
```

本机模式仅接受回环访问。开发时可使用 Vite 代理地址或直接使用后端地址。企业环境使用配置好的 HTTPS 站点，代理保留 Authorization、Retry-After 和 SSE，关闭流式响应缓冲，配置足够长的超时。

## 请求与响应

| 字段 | 规则 |
| --- | --- |
| question | 必填，去除两端空白后 1 至 2000 个字符 |
| user_id | 业务用户标识，最多 128 个字符。省略时只允许单轮问答 |
| conversation_id | 首轮不传。追问时沿用同一密钥和用户标识，传入上轮返回的 ID |
| request_id | 建议调用端在发送前生成，最多 128 个字符。省略时服务端生成 |
| stream | 布尔值，默认 false。true 返回 SSE |
| web_search | 布尔值，每轮默认 false。true 允许按需联网，要求密钥已获授权 |

密钥绑定的系统版本固定。请求不接受草稿、版本覆盖、模型配置和自带历史。每次首次提交均会校验版本和知识源。新版本发布后，旧密钥仍调用原版本。

### 允许联网搜索

新旧密钥默认都没有联网权限。管理员在「API 服务 → 密钥管理」打开对应密钥的「允许联网搜索」，或在创建时开启。开启前请确认允许向外部服务发送查询关键词，关键词可能包含内部面料编号。服务端需要[配置搜索服务](../README.md#联网搜索配置可选)，例如启用 JSON 输出的 SearXNG。

PowerShell 请求体中使用 `web_search = $true`。多轮追问每次单独设置，省略时不会继承上轮开关。回答时会结合问题、知识库证据充分性和 ReAct 工具决策按需搜索。未授权时返回 HTTP 403 和 `web_search_forbidden`，不会执行模型或搜索。关闭权限会阻止后续联网提交和联网请求重放，已受理任务继续使用提交时的授权。禁用或吊销整把密钥仍会停止继续输出。

Python 示例默认关闭两个开关。需要联网时将 `web_search` 设为 `True` 并使用新的请求编号。

```python
import os, uuid, requests

response = requests.post(
    "http://127.0.0.1:8100/api/v1/published/sys_example/chat",
    headers={"Authorization": "Bearer " + os.environ["FQA_API_KEY"]},
    json={"question": "结合面料卡和近期市场趋势，分析纯棉府绸的用途。",
          "stream": False, "web_search": False, "request_id": str(uuid.uuid4())},
    timeout=660,
)
response.raise_for_status()
result = response.json()
print(result["answer"], result["web_search_status"], result["web_sources"])
```

下方为模拟响应，参数和文件名仅用于说明格式。

```json
{
  "request_id": "req_001",
  "conversation_id": "conv_001",
  "system_id": "sys_example",
  "system_version": "v1",
  "answer": "样品的克重为 220 g/m²。网上资料另有衬衫选料建议 [W1]。",
  "verified": true,
  "verification_applicable": true,
  "sources": [{
    "evidence_id": "E1",
    "filename": "面料.xlsx",
    "sheet_name": "样品",
    "row_number": 12,
    "text": "克重：220 g/m²"
  }],
  "web_search_status": "completed",
  "web_sources": [{
    "web_id": "W1",
    "title": "夏季衬衫选料",
    "url": "https://example.com/trends",
    "snippet": "面料选择建议……",
    "source": "example.com",
    "published_at": "2026-05-01"
  }]
}
```

`sources`、`verified` 和 `verification_applicable` 仅对应知识库证据核验。网页来源单独放入 `web_sources`，没有网页来源时返回空数组。JSON 和 SSE 的最终 `completed` 事件提供相同字段。调用记录可查看每轮是否开启联网及最终状态。

| web_search_status | 含义 |
| --- | --- |
| disabled | 本轮关闭联网，历史离线记录按此处理 |
| not_needed | 本轮允许联网，但无需搜索 |
| completed | 已获取并整理网页来源 |
| no_results | 已搜索，没有可用网页 |
| unavailable | 搜索服务被禁用、超时或不可用。保留可用的知识库回答 |
| summary_failed | 网页整理失败，仍返回可用的网页来源和本地答案 |

引用由本轮最终证据生成，未检索到引用时为数组 `[]`。位置字段按资料类型和已有解析结果提供，如工作表和行号、PDF 页码、段落、标题路径、行号范围。表格片段可包含带单位的字段和值，图片片段可包含识别文本。业务前端按不可信文本渲染，避免直接注入 HTML。接口不返回原文件下载地址或完整工作流。一般对话、澄清等情形请结合 `verification_applicable` 判断是否适用知识验证。

## 流式调用与重试

以下示例同时启用联网和 SSE，需要密钥已获授权。

```bash
curl -N 'http://127.0.0.1:8100/api/v1/published/sys_example/chat' \
  -H "Authorization: Bearer $FQA_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"question":"请联网查询近期夏季衬衫选料趋势。","stream":true,"web_search":true,"user_id":"employee_001","request_id":"unique-001"}'
```

- `started` 返回请求、会话、系统和版本标识。忽略以冒号开头的保活行。
- 预览事件含 `sequence`、`part`、`text`。对同一 part，`answer_reset` 清空，`answer_delta` 追加，`answer_done` 替换。一个分段结束后仍可能重试或继续生成其他分段。
- `completed` 返回与 JSON 模式相同的完整结果，此时再展示最终引用和验证状态。部分运行可能直接返回最终答案。收到 `error` 时不要将预览作为完整答案。
- 连接断开后已接受的任务继续执行。同一密钥、用户、请求 ID、问题和原始会话参数可重新获取该次结果，允许切换 JSON 或 SSE。重连时清空预览，从头回放。若首次请求没有 conversation_id，重试仍须省略它。
- 同一请求 ID 的失败结果也会复用。重试时保持 `web_search` 与原请求一致，省略等同于 false。改变联网设置请使用新 ID，复用原 ID 会返回 409，未授权联网优先返回 403。省略用户标识的请求共用该密钥下的匿名范围，请使用不可预测的唯一请求 ID。

| HTTP 状态 | 处理方式 |
| --- | --- |
| 401 / 403 | 检查密钥有效性、系统绑定和访问环境 |
| 404 | 核对所属用户和会话 |
| 409 | 检查请求编号冲突或版本资料是否可用 |
| 422 | 核对请求字段、类型和长度 |
| 429 | 单密钥滚动 60 秒内已达到新问答上限，按 Retry-After 等待 |
| 503 | service_busy 表示网页或 API 占用实时问答执行槽，等待 5 秒再重试。其他错误结合错误码和管理员记录处理 |
| 504 | 执行超时，检查运行详情后决定是否重发 |

对外接口错误包含 `request_id` 和 `error.code`、`error.message`，可重试的繁忙和限流响应包含 `Retry-After` 秒数。SSE 已开始后通过 error 事件报告失败。

## 管理与存储

管理端沿用管理员会话，写请求保留 Origin 和 CSRF 校验。密钥支持改名、禁用、启用、永久吊销和创建时设置到期时间。禁用或吊销会阻止新请求并停止继续输出，不保证已经发往模型供应商的任务停止计费。换密钥后需新建会话。删除系统会使关联密钥失效，保留既有运行档案。

- `GET/POST /api/v1/systems/{system_id}/versions/{version}/api-keys` 查询和创建。创建时传 name，可选 expires_at 为带时区时间。
- `PATCH/DELETE /api/v1/api-keys/{key_id}` 修改名称、状态（enabled 或 disabled）、联网权限或吊销。创建、修改、查询密钥时使用布尔字段 `allow_web_search`。改名或调整联网权限无需重新生成密钥。
- `GET /api/v1/api-keys/{key_id}/calls` 支持 status、start、end、page、size。时间使用 Unix 秒，包含起点，不包含终点。默认每页 20 条，上限 100 条。
- `GET /api/v1/api-keys/{key_id}/stats` 获取累计统计。成功率按已结束的任务计算，Token 只累计有记录的用量。

调用记录按已接受的新任务计数，不重复统计幂等回放和提交前拒绝的请求。`MAQA_API_REQUESTS_PER_MINUTE` 默认为 20。首次启动自动在当前运行库增量建立四张 api_ 表。密钥只保存摘要及脱敏后缀。API 会话独立于网页聊天列表，管理员可在运行详情查看问题、答案和轨迹。备份运行库时需按业务资料管理，另行保留系统、协议和知识库数据。

import { useState } from 'react'
import { Alert, Button, Tabs } from 'antd'

export function CopyButton({ text, label = '复制' }: { text: string; label?: string }) {
  const [feedback, setFeedback] = useState('')
  return <Button size="small" onClick={async () => {
    try {
      await navigator.clipboard.writeText(text)
      setFeedback('已复制')
    } catch {
      setFeedback('请手动复制')
    }
    window.setTimeout(() => setFeedback(''), 2000)
  }}>{feedback || label}</Button>
}

export default function PublishedGuide({ url, version }: { url: string; version: string }) {
  const examples = {
    PowerShell: `$headers = @{ Authorization = "Bearer $env:FQA_API_KEY" }
$body = @{
  question = "MF-301783 的成分是什么？"
  user_id = "employee_001"
  request_id = [guid]::NewGuid().ToString()
  stream = $false
  web_search = $false
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "${url}" -Headers $headers -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))`,
    Python: `import os, uuid, requests

def ask(question, conversation_id=None, web_search=False):
    response = requests.post("${url}",
        headers={"Authorization": "Bearer " + os.environ["FQA_API_KEY"]},
        json={"question": question, "user_id": "employee_001",
              "conversation_id": conversation_id,
              "stream": False, "web_search": web_search,
              "request_id": str(uuid.uuid4())}, timeout=660)
    response.raise_for_status()
    return response.json()

first = ask("MF-301783 的成分是什么？")
print(first["answer"], first["sources"], first["web_sources"])
print(ask("它的克重呢？", first["conversation_id"]))`,
    'curl · SSE': `curl -N "${url}" \\
  -H "Authorization: Bearer $FQA_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"question":"请联网查询最新的夏季衬衫面料趋势。","stream":true,"web_search":true}'`,
  }
  return <div className="pub-guide">
    <Alert type="info" title="仅供业务后端调用" description="在调用端将密钥保存到 FQA_API_KEY 环境变量。请勿将密钥写入网页、代码仓库或日志。" />
    <Tabs items={Object.entries(examples).map(([label, code]) => ({ key: label, label,
      children: <>{label === 'curl · SSE' && <p>此示例同时开启流式回答和联网搜索，需要已授权联网的密钥。</p>}
        <CopyButton text={code} label="复制示例" /><pre>{code}</pre></> }))} />
    <h3>请求参数</h3>
    <dl>
      <dt>question</dt><dd>必填，问题最多 2000 个字符。</dd>
      <dt>user_id</dt><dd>业务后端确定的用户标识。多轮对话从首轮起保持一致。</dd>
      <dt>conversation_id</dt><dd>追问时传入上轮返回的会话 ID，使用同一密钥。</dd>
      <dt>request_id</dt><dd>每轮使用新 ID，断线重试沿用原 ID 和相同问题。省略时自动生成。</dd>
      <dt>stream</dt><dd>默认 false，返回 JSON。设为 true 时接收 SSE。</dd>
      <dt>web_search</dt><dd>每轮默认 false。管理员给密钥授权后，设为 true 允许按需搜索。重试时保持原值。</dd>
    </dl>
    <h3>联网与知识库联合回答示例</h3>
    <pre>{JSON.stringify({ request_id: 'req_001', conversation_id: 'conv_001', system_id: url.split('/').at(-2),
      system_version: version, answer: '根据面料资料……', verified: true, verification_applicable: true,
      sources: [{ evidence_id: 'E1', filename: '面料.xlsx', sheet_name: '样品', row_number: 12, text: '成分：棉' }],
      web_search_status: 'completed',
      web_sources: [{ web_id: 'W1', title: '夏季面料趋势', url: 'https://example.com/trends',
        snippet: '夏季衬衫面料……', source: 'example.com', published_at: '2026-05-01' }] }, null, 2)}</pre>
    <p>sources 和 verified 仅对应知识库。web_sources 单列网页来源，未获得来源时为空数组。</p>
    <p>web_search_status 可为 disabled（关闭）、not_needed（无需搜索）、completed（已整理）、
      no_results（无结果）、unavailable（服务不可用）或 summary_failed（整理失败）。</p>
    <p>未授权的密钥请求联网会收到 403 web_search_forbidden。请在密钥管理中授权，或关闭本轮联网。</p>
    <p>流式响应以 started 开始。按 part 分段处理，answer_reset 清空片段，answer_delta 追加，answer_done 替换。以 completed 中的答案和引用为准，error 表示本轮失败。</p>
    <p>密钥无效返回 401，越权返回 403。限流 429 或服务忙 503 时按 Retry-After 的秒数等待后重试。</p>
  </div>
}

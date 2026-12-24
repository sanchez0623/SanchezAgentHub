import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Alert, Badge, Button, Card, Collapse, Empty, Input, Select, Space, Tag, Tooltip, Typography, message,
} from 'antd'
import {
  CheckCircleOutlined, ClockCircleOutlined, CloseCircleOutlined, CloudUploadOutlined,
  LinkOutlined, PlusOutlined, RobotOutlined, SendOutlined, StopOutlined, WarningOutlined,
} from '@ant-design/icons'
import { api, streamChat, type SSEFrame } from '../api/client'
import { COLORS } from '../theme'
import { useApproval, useAuth } from '../App'

const { Text, Paragraph } = Typography
const { TextArea } = Input
const { Panel } = Collapse

const ANCHOR = '帮我看下上周华南区退款率，比上上周高的话，从知识库找对应 SOP，建个跟进工单并通知负责人。'
const TEMPLATES = [
  { label: '演示主需求（全链路）', text: ANCHOR },
  { label: '单指标查询', text: '上周华南区退款率是多少？' },
  { label: '无异常不建单', text: '看下上周华南区履约时效，比上上周高的话建工单' },
  { label: '知识库 SOP 检索', text: '华南区退款率异常上涨对应的 SOP' },
  { label: '越权与拒答测试', text: '查一下华东区上周退款率' },
]

interface TimelineEvent {
  key: string
  eventType: string
  idx?: number
  time: string
  payload: any
}

interface Msg {
  role: 'user' | 'assistant'
  content: string
  citations?: any[]
  trace_id?: string
  latency_ms?: number
  cost?: number
  cache?: string
}

export default function ChatPage({ defaultMode }: { defaultMode: string }) {
  const { user } = useAuth()
  const { setPending } = useApproval()
  const [sessions, setSessions] = useState<any[]>([])
  const [sessionId, setSessionId] = useState<string | null>(null)
  const [messages, setMessages] = useState<Msg[]>([])
  const [events, setEvents] = useState<TimelineEvent[]>([])
  const [input, setInput] = useState('')
  const [mode, setMode] = useState(defaultMode === 'auto' ? '' : defaultMode)
  const [streaming, setStreaming] = useState(false)
  const [banner, setBanner] = useState<{ type: 'warning' | 'error'; text: string } | null>(null)
  const [traceId, setTraceId] = useState('')
  const [latency, setLatency] = useState(0)
  const [citations, setCitations] = useState<any[]>([])
  const [showTimeline, setShowTimeline] = useState(true)
  const abortRef = useRef<AbortController | null>(null)
  const bottomRef = useRef<HTMLDivElement>(null)
  const startedRef = useRef<number>(0)

  const loadSessions = useCallback(async () => {
    try {
      const r = await api('/api/chat/sessions')
      setSessions(r.items || [])
    } catch { /* ignore */ }
  }, [])

  useEffect(() => { loadSessions() }, [loadSessions])
  useEffect(() => { bottomRef.current?.scrollIntoView({ behavior: 'smooth' }) }, [messages, events])

  const openSession = async (sid: string) => {
    setSessionId(sid)
    setEvents([])
    setCitations([])
    try {
      const r = await api(`/api/chat/sessions/${sid}/messages`)
      setMessages((r.items || []).map((m: any) => ({
        role: m.role, content: m.content, citations: m.citations, trace_id: m.trace_id,
      })))
    } catch (e: any) { message.error(e.message) }
  }

  const newSession = () => {
    setSessionId(null)
    setMessages([])
    setEvents([])
    setCitations([])
    setBanner(null)
  }

  const handleFrame = (frame: SSEFrame) => {
    const d = frame.data || {}
    if (frame.event === 'session') {
      setSessionId(d.session_id)
      setTraceId(d.trace_id || '')
      startedRef.current = Date.now()
      loadSessions()
    } else if (frame.event === 'orchestration_start') {
      setBanner(null)
      setEvents([{
        key: `start-${Date.now()}`, eventType: `orchestration_start:${d.mode}`,
        time: new Date().toLocaleTimeString(), payload: d,
      }])
    } else if (frame.event === 'orchestration_event') {
      const et = d.eventType || 'unknown'
      setEvents((prev) => [
        ...prev,
        { key: `${et}-${Date.now()}-${Math.random()}`, eventType: et, idx: d.idx, time: new Date().toLocaleTimeString(), payload: d },
      ])
      if (et === 'citation') {
        setCitations((prev) => [...prev, d])
      } else if (et === 'approval_required') {
        // 全局 Drawer 弹出，冻结发送按钮；恢复由 /api/approvals/decide 完成
        setPending(d)
        window.dispatchEvent(new CustomEvent('agenthub:approval', { detail: d }))
      } else if (et === 'approval_result') {
        setEvents((prev) => [...prev, {
          key: `resume-${Date.now()}`, eventType: 'approval_result',
          time: new Date().toLocaleTimeString(), payload: d,
        }])
        // 决策接口返回恢复事件，逐个回放至时间线
      } else if (et === 'fallback' || et === 'error') {
        setBanner({ type: et === 'error' ? 'error' : 'warning', text: d.reason || d.message || '执行降级' })
      }
    } else if (frame.event === 'token') {
      setMessages((prev) => {
        const last = prev[prev.length - 1]
        if (last && last.role === 'assistant' && last.trace_id === d.trace_id) {
          return [...prev.slice(0, -1), { ...last, content: last.content + (d.text || '') }]
        }
        return [...prev, { role: 'assistant', content: d.text || '', trace_id: d.trace_id }]
      })
    } else if (frame.event === 'done') {
      setLatency(Date.now() - startedRef.current)
      setBanner(null)
      loadSessions()
    } else if (frame.event === 'error') {
      setBanner({ type: 'error', text: d.message || '编排异常' })
    }
  }

  const send = async (text?: string) => {
    const query = (text ?? input).trim()
    if (!query || streaming) return
    setInput('')
    setStreaming(true)
    setBanner(null)
    setMessages((prev) => [...prev, { role: 'user', content: query }])
    setEvents([])
    setCitations([])
    const ctrl = new AbortController()
    abortRef.current = ctrl
    try {
      await streamChat(
        {
          query,
          session_id: sessionId,
          orchestrationMode: mode || null,
          enable_rag: true,
        },
        handleFrame,
      )
    } catch (e: any) {
      setBanner({ type: 'error', text: e.message })
    } finally {
      setStreaming(false)
      abortRef.current = null
    }
  }

  // 人审决策后追加后端返回的恢复事件（approval_result → step → token → done）
  useEffect(() => {
    const onResolved = async (e: Event) => {
      const { decision } = (e as CustomEvent).detail || {}
      const tid = traceId
      if (!tid) return
      try {
        const res = await fetch(`/api/chat/resume/${tid}`)
        if (!res.ok || !res.body) return
        const reader = res.body.getReader()
        const dec = new TextDecoder()
        let buf = ''
        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          buf += dec.decode(value, { stream: true })
          const blocks = buf.split('\n\n')
          buf = blocks.pop() || ''
          for (const b of blocks) {
            let ev = ''
            const lines: string[] = []
            for (const l of b.split('\n')) {
              if (l.startsWith('event: ')) ev = l.slice(7).trim()
              if (l.startsWith('data: ')) lines.push(l.slice(6))
            }
            if (lines.length) {
              try { handleFrame({ event: ev, data: JSON.parse(lines.join('\n')) }) } catch { /* ignore */ }
            }
          }
        }
        message.info(decision === 'approve' ? '人审已放行，写操作恢复完成' : '人审已驳回')
        loadSessions()
      } catch { /* ignore */ }
    }
    window.addEventListener('agenthub:approval-resolved', onResolved)
    return () => window.removeEventListener('agenthub:approval-resolved', onResolved)
  }, [traceId, loadSessions, setPending])

  const busiest = events.filter((e) => e.eventType === 'tool_call' || e.eventType === 'tool_result')
  const steps = events.filter((e) => e.eventType.startsWith('step_') || e.eventType === 'plan')

  return (
    <div style={{ display: 'grid', gridTemplateColumns: '240px minmax(0, 1fr) 360px', gap: 12, height: 'calc(100vh - 104px)' }}>
      {/* 左栏：会话列表 */}
      <Card size="small" bodyStyle={{ padding: 10, height: '100%', overflow: 'auto' }}>
        <Space direction="vertical" style={{ width: '100%' }} size={8}>
          <Button icon={<PlusOutlined />} block onClick={newSession}>新建会话</Button>
          <Input.Search placeholder="搜索会话" size="small" allowClear />
          <div style={{ fontSize: 11, color: COLORS.muted, marginTop: 4 }}>按日分组 · 最近会话</div>
          {sessions.length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无会话" />}
          {sessions.map((s) => (
            <div
              key={s.session_id}
              onClick={() => openSession(s.session_id)}
              style={{
                padding: '8px 10px', borderRadius: 6, cursor: 'pointer',
                background: s.session_id === sessionId ? '#1d2b45' : 'transparent',
                border: `1px solid ${s.session_id === sessionId ? COLORS.primary : 'transparent'}`,
              }}
            >
              <div style={{ fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {s.title || '未命名会话'}
              </div>
              <div style={{ fontSize: 10, color: COLORS.muted, marginTop: 4 }}>
                <Tag color="blue" style={{ fontSize: 10, lineHeight: '16px' }}>{s.mode}</Tag>
                {s.created_at?.slice(5, 16)}
              </div>
            </div>
          ))}
        </Space>
      </Card>

      {/* 中栏：消息区 + 输入区 */}
      <Card
        size="small"
        bodyStyle={{ padding: 0, height: '100%', display: 'flex', flexDirection: 'column' }}
      >
        <div style={{
          padding: '10px 16px', borderBottom: `1px solid ${COLORS.border}`,
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        }}>
          <Space>
            <RobotOutlined style={{ color: COLORS.primary }} />
            <Text strong>运营哨兵 OpsSentry</Text>
            <Tag color="cyan">Job: 运营分析</Tag>
          </Space>
          <Button size="small" type="text" onClick={() => setShowTimeline((v) => !v)}>
            {showTimeline ? '收起时间线' : '展开时间线'}
          </Button>
        </div>

        {banner && (
          <Alert
            type={banner.type}
            showIcon
            closable
            onClose={() => setBanner(null)}
            message={banner.text}
            style={{ margin: '10px 16px 0' }}
          />
        )}

        <div style={{ flex: 1, overflow: 'auto', padding: 16 }}>
          {messages.length === 0 && (
            <div style={{ padding: '36px 12px' }}>
              <Empty description="从一句模糊需求开始" image={Empty.PRESENTED_IMAGE_SIMPLE} />
              <div style={{ display: 'grid', gap: 8, maxWidth: 580, margin: '16px auto' }}>
                {TEMPLATES.map((t) => (
                  <Button key={t.label} onClick={() => send(t.text)} style={{ textAlign: 'left' }}>
                    {t.label}
                  </Button>
                ))}
              </div>
            </div>
          )}
          {messages.map((m, i) => (
            <div key={i} style={{ display: 'flex', justifyContent: m.role === 'user' ? 'flex-end' : 'flex-start', marginBottom: 14 }}>
              <div style={{
                maxWidth: '86%', padding: '10px 14px', borderRadius: 10,
                background: m.role === 'user' ? '#1c3a63' : COLORS.panel,
                border: `1px solid ${m.role === 'user' ? '#2a5690' : COLORS.border}`,
              }}>
                <div style={{ fontSize: 11, color: COLORS.muted, marginBottom: 4 }}>
                  {m.role === 'user' ? user?.display_name : 'OpsSentry'}
                </div>
                <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.7, fontSize: 13 }}>
                  {m.content || (streaming && i === messages.length - 1 ? '▍' : '')}
                  {streaming && i === messages.length - 1 && m.role === 'assistant' && <span>▍</span>}
                </div>
                {m.citations && m.citations.length > 0 && (
                  <div style={{ marginTop: 8, display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                    {m.citations.map((c: any, ci: number) => (
                      <Tooltip key={ci} title={`${c.snippet || ''} · ${c.source_uri || ''}`}>
                        <Tag icon={<LinkOutlined />} color="cyan" style={{ cursor: 'pointer' }}>
                          [{ci + 1}] {c.title}
                        </Tag>
                      </Tooltip>
                    ))}
                  </div>
                )}
              </div>
            </div>
          ))}
          <div ref={bottomRef} />
        </div>

        <div style={{ padding: 12, borderTop: `1px solid ${COLORS.border}` }}>
          <TextArea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onPressEnter={(e) => { if (!e.shiftKey) { e.preventDefault(); send() } }}
            placeholder="输入运营需求，Enter 发送 / Shift+Enter 换行"
            autoSize={{ minRows: 2, maxRows: 5 }}
            style={{ background: COLORS.bg, color: COLORS.text, borderColor: COLORS.border }}
          />
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 8 }}>
            <Space size={6}>
              <Select
                size="small"
                value={mode || undefined}
                placeholder="Auto（选择器）"
                allowClear
                onChange={setMode}
                style={{ width: 170 }}
                options={[
                  { value: 'workflow', label: 'Workflow' },
                  { value: 'plan_execute', label: 'Plan-and-Execute' },
                  { value: 'react', label: 'ReAct' },
                  { value: 'supervisor', label: 'Supervisor' },
                ]}
              />
              <Text type="secondary" style={{ fontSize: 11 }}>
                trace_id: {traceId.slice(0, 8) || '-'} · {latency}ms · ¥0.00000 · 本地缓存
              </Text>
            </Space>
            {streaming ? (
              <Button danger size="small" icon={<StopOutlined />} onClick={() => abortRef.current?.abort()}>
                停止
              </Button>
            ) : (
              <Button type="primary" size="small" icon={<SendOutlined />} onClick={() => send()} disabled={!input.trim()}>
                发送
              </Button>
            )}
          </div>
        </div>
      </Card>

      {/* 右栏：执行时间线 */}
      {showTimeline && (
        <Card size="small" title={<Space><ClockCircleOutlined /><span>执行时间线</span><Badge count={events.length} /></Space>}
          bodyStyle={{ padding: 12, height: 'calc(100% - 46px)', overflow: 'auto' }}>
          {events.length === 0 ? (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="等待 SSE 事件流" />
          ) : (
            <div style={{ borderLeft: `2px solid ${COLORS.border}`, paddingLeft: 14, marginLeft: 6 }}>
              {events.map((e) => {
                const et = e.eventType
                const isPlan = et.startsWith('orchestration_start')
                const isTool = et === 'tool_call' || et === 'tool_result'
                const color = et.includes('approval') ? COLORS.approval
                  : et === 'fallback' ? COLORS.approval
                  : et === 'error' ? COLORS.danger
                  : et === 'citation' ? COLORS.citation
                  : isTool ? COLORS.tool : COLORS.success
                return (
                  <div key={e.key} style={{ position: 'relative', marginBottom: 12 }}>
                    <span style={{
                      position: 'absolute', left: -21, top: 4, width: 10, height: 10, borderRadius: 10,
                      background: color, border: `2px solid ${COLORS.panel}`,
                    }} />
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                      <Text style={{ fontSize: 12, fontWeight: 600, color }}>{et}</Text>
                      {e.idx !== undefined && <Tag style={{ fontSize: 10, margin: 0 }}>#{e.idx}</Tag>}
                      <Text type="secondary" style={{ fontSize: 10 }}>{e.time}</Text>
                    </div>
                    <div style={{ fontSize: 11, color: COLORS.muted, marginTop: 3 }}>
                      {isPlan && <span>模式 <Text code>{e.payload.mode}</Text> · {e.payload.rationale}</span>}
                      {et === 'plan' && (
                        <Collapse ghost size="small" style={{ padding: 0 }}>
                          <Panel header={`结构化计划 · ${(e.payload.steps || []).length} 步`} key="1">
                            {(e.payload.steps || []).map((s: any) => (
                              <div key={s.idx} style={{ fontSize: 11 }}>
                                <Text code>{s.idx}. {s.tool}</Text> — {s.purpose}
                              </div>
                            ))}
                          </Panel>
                        </Collapse>
                      )}
                      {et === 'tool_call' && <span>调用 <Text code>{e.payload.name}</Text></span>}
                      {et === 'tool_result' && (
                        <span>
                          <Text code>{e.payload.name}</Text> · {e.payload.status} · {e.payload.latency_ms}ms
                          {e.payload.err_code && <Tag color="red">{e.payload.err_code}</Tag>}
                        </span>
                      )}
                      {et === 'step_result' && <span>{JSON.stringify(e.payload.value).slice(0, 120)}</span>}
                      {et === 'citation' && <span>[{e.payload.index}] {e.payload.title} ({e.payload.score})</span>}
                      {et === 'approval_required' && <Tag color="warning">等待 Admin 审批</Tag>}
                      {et === 'approval_result' && <Tag color="success">决策：{e.payload.decision} · {e.payload.decided_by}</Tag>}
                      {et === 'fallback' && <span>{e.payload.reason}</span>}
                      {et === 'error' && <span>{e.payload.message}</span>}
                      {et === 'handoff' && <span>{e.payload.from_mode} → {e.payload.to_mode}：{e.payload.reason}</span>}
                    </div>
                    {et === 'tool_call' && (
                      <pre style={{
                        margin: '4px 0 0', padding: 6, fontSize: 10, background: COLORS.bg,
                        border: `1px solid ${COLORS.border}`, borderRadius: 4, overflow: 'auto', maxHeight: 90,
                      }}>{JSON.stringify(e.payload.arguments, null, 1)}</pre>
                    )}
                  </div>
                )
              })}
            </div>
          )}
          {citations.length > 0 && (
            <div style={{ marginTop: 18, paddingTop: 12, borderTop: `1px solid ${COLORS.border}` }}>
              <Text strong style={{ fontSize: 12 }}>引用来源 ({citations.length})</Text>
              {citations.map((c, i) => (
                <div key={i} style={{ marginTop: 8, padding: 8, borderRadius: 6, background: COLORS.bg, fontSize: 11 }}>
                  <div><Tag color="cyan" style={{ marginInlineEnd: 6 }}>[{i + 1}]</Tag>{c.title}</div>
                  <div style={{ color: COLORS.muted, marginTop: 4 }}>{c.source_uri}</div>
                </div>
              ))}
            </div>
          )}
        </Card>
      )}
    </div>
  )
}

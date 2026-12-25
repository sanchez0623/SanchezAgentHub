import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import {
  Alert, Badge, Button, Card, Collapse, Empty, Input, Popconfirm, Select, Space, Tag, Tooltip, Typography, message,
} from 'antd'
import {
  ClockCircleOutlined, DeleteOutlined, LinkOutlined, PlusOutlined, RobotOutlined, SendOutlined, StopOutlined, UserOutlined,
} from '@ant-design/icons'
import { api, getToken, streamChat, type SSEFrame } from '../api/client'
import { COLORS } from '../theme'
import { useApproval, useAuth } from '../App'

const { Text } = Typography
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

const cardStyle: CSSProperties = {
  height: '100%',
  display: 'flex',
  flexDirection: 'column',
  overflow: 'hidden',
  background: COLORS.panel,
}

const cardBody: CSSProperties = {
  padding: 0,
  flex: 1,
  minHeight: 0,
  display: 'flex',
  flexDirection: 'column',
  overflow: 'hidden',
}

/** 固定高度 + 内部滚动/换行的 JSON 代码块，长结果不会撑破时间线 */
function CodeBox({ value, maxHeight = 96 }: { value: unknown; maxHeight?: number }) {
  let text: string
  try {
    text = typeof value === 'string' ? value : JSON.stringify(value, null, 2) ?? String(value)
  } catch {
    text = String(value)
  }
  return (
    <pre className="ah-code" style={{ maxHeight }}>{text}</pre>
  )
}

function summarize(value: any): string {
  if (value == null) return '-'
  if (typeof value !== 'object') return String(value)
  if ('rows' in value) return `rows: ${(value.rows || []).length}`
  if ('hit_count' in value) return `命中 ${value.hit_count} 条 · top: ${value.top_title || '-'}`
  if ('refused' in value) return `${value.refused ? '拒答' : '命中'}: ${value.reason || ''}`
  const s = JSON.stringify(value)
  return s.length > 96 ? `${s.slice(0, 96)}…` : s
}

export default function ChatPage({ defaultMode }: { defaultMode: string }) {
  const { user } = useAuth()
  const { setPending, refreshCount } = useApproval()
  const [sessions, setSessions] = useState<any[]>([])
  const [sessionQuery, setSessionQuery] = useState('')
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
  const sessionIdRef = useRef<string | null>(sessionId)
  sessionIdRef.current = sessionId
  const msgBoxRef = useRef<HTMLDivElement>(null)
  const tlBoxRef = useRef<HTMLDivElement>(null)
  const startedRef = useRef<number>(0)

  const loadSessions = useCallback(async () => {
    try {
      const r = await api('/api/chat/sessions')
      setSessions(r.items || [])
    } catch { /* ignore */ }
  }, [])

  useEffect(() => { loadSessions() }, [loadSessions])

  // 只在各自滚动容器内滚到底，避免 scrollIntoView 带动整页滚动
  useEffect(() => {
    const el = msgBoxRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [messages])
  useEffect(() => {
    const el = tlBoxRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [events])

  const filteredSessions = useMemo(() => {
    const q = sessionQuery.trim().toLowerCase()
    if (!q) return sessions
    return sessions.filter((s) => String(s.title || '').toLowerCase().includes(q))
  }, [sessions, sessionQuery])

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

  const removeSession = async (sid: string) => {
    try {
      const res = await api(`/api/chat/sessions/${encodeURIComponent(sid)}`, { method: 'DELETE' })
      setSessions((prev) => prev.filter((s) => s.session_id !== sid))
      if (sessionIdRef.current === sid) {
        setSessionId(null)
        setMessages([])
        setEvents([])
        setCitations([])
        setBanner(null)
      }
      refreshCount()
      const n = res?.withdrawn_approvals || 0
      message.success(n > 0 ? `会话已删除，关联的 ${n} 条待审审批已同步撤回（未执行）` : '会话已删除')
    } catch (e: any) { message.error(e.message) }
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
      const { decision, thread_id, session_id } = (e as CustomEvent).detail || {}
      const tid = thread_id || session_id || ''
      if (!tid) return
      // 仅当当前打开的就是该审批所属会话时回放消息流，避免串写到别的会话窗口
      if (sessionIdRef.current && session_id && sessionIdRef.current !== session_id) {
        loadSessions()
        message.info(`另一会话的人审已${decision === 'approve' ? '批准执行' : '驳回'}，可在左侧打开该会话查看结果`)
        return
      }
      if (!sessionIdRef.current) {
        loadSessions()
        message.info(`人审已${decision === 'approve' ? '批准执行' : '驳回'}，请在左侧会话列表打开查看结果`)
        return
      }
      try {
        const res = await fetch(`/api/chat/resume/${encodeURIComponent(tid)}`, {
          headers: { Authorization: `Bearer ${getToken()}` },
        })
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

  return (
    <div style={{
      display: 'grid',
      gridTemplateColumns: showTimeline ? '248px minmax(0, 1fr) 380px' : '248px minmax(0, 1fr)',
      gap: 12,
      height: '100%',
      minHeight: 0,
    }}>
      {/* 左栏：会话列表（头部固定，列表内部滚动） */}
      <Card style={cardStyle} styles={{ body: cardBody }}>
        <div style={{ flex: 'none', padding: '10px 10px 8px', display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 8 }}>
          <Button icon={<PlusOutlined />} block onClick={newSession}>新建会话</Button>
          <Input
            placeholder="搜索会话"
            size="small"
            allowClear
            value={sessionQuery}
            onChange={(e) => setSessionQuery(e.target.value)}
          />
        </div>
        <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden', padding: '0 8px 10px' }}>
          {filteredSessions.length === 0 ? (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={sessionQuery ? '无匹配会话' : '暂无会话'}
              style={{ marginTop: 24 }}
            />
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 6 }}>
              {filteredSessions.map((s) => {
                const active = s.session_id === sessionId
                return (
                  <div
                    key={s.session_id}
                    className="ah-session-item"
                    onClick={() => openSession(s.session_id)}
                    style={{
                      padding: '8px 10px', borderRadius: 7, cursor: 'pointer',
                      background: active ? '#1b2942' : 'transparent',
                      border: `1px solid ${active ? COLORS.primary : 'transparent'}`,
                    }}
                  >
                    <div style={{
                      fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap', lineHeight: '18px',
                    }}>
                      {s.title || '未命名会话'}
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginTop: 4 }}>
                      <Tag color="blue" style={{ fontSize: 10, lineHeight: '15px', marginInlineEnd: 0, paddingInline: 5 }}>
                        {s.mode}
                      </Tag>
                      <Text type="secondary" style={{ fontSize: 10 }}>{s.created_at?.slice(5, 16)}</Text>
                      <Popconfirm
                        title="删除该会话？"
                        description="将从会话列表移除"
                        okText="删除"
                        cancelText="取消"
                        okButtonProps={{ danger: true }}
                        onConfirm={(e) => { e?.stopPropagation(); removeSession(s.session_id) }}
                        onCancel={(e) => e?.stopPropagation()}
                      >
                        <Button
                          type="text"
                          size="small"
                          danger
                          icon={<DeleteOutlined />}
                          onClick={(e) => e.stopPropagation()}
                          style={{ marginLeft: 'auto', width: 22, height: 22, minWidth: 22, padding: 0 }}
                        />
                      </Popconfirm>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </Card>

      {/* 中栏：消息区（固定高度内部滚动）+ 底部输入区（固定） */}
      <Card style={cardStyle} styles={{ body: cardBody }}>
        <div style={{
          flex: 'none', padding: '10px 16px', borderBottom: `1px solid ${COLORS.border}`,
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        }}>
          <Space size={8}>
            <RobotOutlined style={{ color: COLORS.primary }} />
            <Text strong>运营哨兵 OpsSentry</Text>
            <Tag color="cyan" style={{ marginInlineEnd: 0 }}>Job: 运营分析</Tag>
          </Space>
          <Button size="small" type="text" onClick={() => setShowTimeline((v) => !v)}>
            {showTimeline ? '收起时间线' : '展开时间线'}
          </Button>
        </div>

        {banner && (
          <div style={{ flex: 'none', padding: '8px 12px 0' }}>
            <Alert
              type={banner.type}
              showIcon
              closable
              onClose={() => setBanner(null)}
              message={banner.text}
              style={{ fontSize: 12 }}
            />
          </div>
        )}

        <div ref={msgBoxRef} style={{ flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden', padding: '16px 18px' }}>
          {messages.length === 0 && (
            <div style={{ padding: '28px 8px' }}>
              <Empty description="从一句模糊需求开始" image={Empty.PRESENTED_IMAGE_SIMPLE} />
              <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 8, maxWidth: 560, margin: '16px auto 0' }}>
                {TEMPLATES.map((t) => (
                  <div
                    key={t.label}
                    className="ah-template-item"
                    onClick={() => send(t.text)}
                    style={{
                      cursor: 'pointer', padding: '9px 12px', borderRadius: 8,
                      border: `1px solid ${COLORS.border}`, background: '#141822',
                      transition: 'border-color 0.15s ease, background 0.15s ease',
                    }}
                  >
                    <div style={{ fontSize: 12, fontWeight: 600, color: COLORS.text }}>{t.label}</div>
                    <div style={{
                      fontSize: 11, color: COLORS.muted, marginTop: 3,
                      overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                    }}>
                      {t.text}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
          {messages.map((m, i) => {
            const isUser = m.role === 'user'
            const isLast = i === messages.length - 1
            return (
              <div
                key={i}
                className="ah-msg-enter"
                style={{
                  display: 'flex', gap: 10, marginBottom: 16, alignItems: 'flex-start',
                  flexDirection: isUser ? 'row-reverse' : 'row',
                }}
              >
                <div style={{
                  flex: 'none', width: 28, height: 28, borderRadius: 8, display: 'grid', placeItems: 'center',
                  background: isUser ? '#1d3557' : '#1c2738',
                  color: isUser ? '#93c5fd' : COLORS.primary, fontSize: 13,
                }}>
                  {isUser ? <UserOutlined /> : <RobotOutlined />}
                </div>
                <div style={{
                  maxWidth: '78%', minWidth: 0, padding: '9px 12px', borderRadius: 10,
                  background: isUser ? '#1a3559' : '#141822',
                  border: `1px solid ${isUser ? '#2a5288' : COLORS.border}`,
                }}>
                  <div style={{ fontSize: 11, color: COLORS.muted, marginBottom: 4 }}>
                    {isUser ? (user?.display_name || '我') : 'OpsSentry'}
                  </div>
                  <div style={{
                    whiteSpace: 'pre-wrap', lineHeight: 1.7, fontSize: 13, overflowWrap: 'anywhere',
                  }}>
                    {m.content || (isLast && streaming ? '' : '')}
                    {isLast && streaming && !isUser && (
                      <span style={{ opacity: 0.75, marginLeft: 2 }}>▍</span>
                    )}
                  </div>
                  {m.citations && m.citations.length > 0 && (
                    <div style={{ marginTop: 8, display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                      {m.citations.map((c: any, ci: number) => (
                        <Tooltip key={ci} title={`${c.snippet || ''} · ${c.source_uri || ''}`}>
                          <Tag icon={<LinkOutlined />} color="cyan" style={{ cursor: 'pointer', marginInlineEnd: 0 }}>
                            [{ci + 1}] {c.title}
                          </Tag>
                        </Tooltip>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )
          })}
        </div>

        <div style={{ flex: 'none', padding: '10px 14px 12px', borderTop: `1px solid ${COLORS.border}` }}>
          <TextArea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onPressEnter={(e) => { if (!e.shiftKey) { e.preventDefault(); send() } }}
            placeholder="输入运营需求，Enter 发送 / Shift+Enter 换行"
            autoSize={{ minRows: 2, maxRows: 4 }}
            style={{ background: COLORS.bg, color: COLORS.text, borderColor: COLORS.border }}
          />
          <div style={{
            display: 'flex', justifyContent: 'space-between', alignItems: 'center',
            gap: 10, marginTop: 8,
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0, flex: 1 }}>
              <Select
                size="small"
                value={mode || undefined}
                placeholder="Auto（选择器）"
                allowClear
                onChange={setMode}
                style={{ width: 160, flex: 'none' }}
                options={[
                  { value: 'workflow', label: 'Workflow' },
                  { value: 'plan_execute', label: 'Plan-and-Execute' },
                  { value: 'react', label: 'ReAct' },
                  { value: 'supervisor', label: 'Supervisor' },
                ]}
              />
              <Text
                type="secondary"
                style={{
                  fontSize: 11, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
                }}
              >
                trace_id: {traceId.slice(0, 8) || '-'} · {latency}ms · ¥0.00000 · 本地缓存
              </Text>
            </div>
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

      {/* 右栏：执行时间线（头部固定，内容内部滚动） */}
      {showTimeline && (
        <Card style={cardStyle} styles={{ body: cardBody }}>
          <div style={{
            flex: 'none', padding: '10px 14px', borderBottom: `1px solid ${COLORS.border}`,
            display: 'flex', alignItems: 'center', gap: 8,
          }}>
            <ClockCircleOutlined style={{ color: COLORS.citation }} />
            <Text strong style={{ fontSize: 13 }}>执行时间线</Text>
            <Badge count={events.length} showZero size="small" color="#3b82f6" />
          </div>
          <div ref={tlBoxRef} style={{ flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden', padding: '12px 12px 14px' }}>
            {events.length === 0 ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="等待 SSE 事件流" style={{ marginTop: 40 }} />
            ) : (
              <div style={{ borderLeft: `2px solid ${COLORS.border}`, paddingLeft: 12, marginLeft: 4 }}>
                {events.map((e) => {
                  const et = e.eventType
                  const isStart = et.startsWith('orchestration_start')
                  const isTool = et === 'tool_call' || et === 'tool_result'
                  const baseEt = et.split(':')[0]
                  const color = et.includes('approval') ? COLORS.approval
                    : et === 'fallback' ? COLORS.approval
                    : et === 'error' ? COLORS.danger
                    : et === 'citation' ? COLORS.citation
                    : isTool ? COLORS.tool
                    : baseEt === 'plan' || baseEt === 'handoff' ? COLORS.primary
                    : COLORS.success
                  const p = e.payload || {}
                  return (
                    <div key={e.key} style={{ position: 'relative', marginBottom: 12 }}>
                      <span style={{
                        position: 'absolute', left: -17, top: 5, width: 8, height: 8, borderRadius: 8,
                        background: color, boxShadow: '0 0 0 2px ' + COLORS.panel,
                      }} />
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        <Text style={{ fontSize: 12, fontWeight: 600, color }}>{baseEt}</Text>
                        {e.idx !== undefined && (
                          <Tag style={{ fontSize: 10, margin: 0, lineHeight: '15px', paddingInline: 5 }}>#{e.idx}</Tag>
                        )}
                        <Text type="secondary" style={{ fontSize: 10 }}>{e.time}</Text>
                      </div>

                      <div style={{ marginTop: 4 }}>
                        {isStart && (
                          <Text type="secondary" style={{ fontSize: 11 }}>
                            模式 <Text code>{p.mode}</Text>
                            {p.rationale ? ` · ${p.rationale}` : ''}
                          </Text>
                        )}
                        {baseEt === 'plan' && (
                          <Collapse ghost size="small" style={{ marginTop: -4 }}>
                            <Panel
                              key="1"
                              header={<span style={{ fontSize: 11 }}>结构化计划 · {(p.steps || []).length} 步</span>}
                            >
                              {(p.steps || []).map((s: any) => (
                                <div key={s.idx} style={{ fontSize: 11, marginBottom: 4, lineHeight: 1.6 }}>
                                  <Text code>{s.idx}. {s.tool}</Text>
                                  <span style={{ color: COLORS.muted }}> — {s.purpose}</span>
                                </div>
                              ))}
                            </Panel>
                          </Collapse>
                        )}
                        {baseEt === 'step_start' && (
                          <Text type="secondary" style={{ fontSize: 11 }}>{p.purpose || p.tool || ''}</Text>
                        )}
                        {baseEt === 'tool_call' && (
                          <>
                            <div style={{ fontSize: 11, color: COLORS.muted }}>
                              调用 <Text code>{p.name}</Text>
                            </div>
                            <CodeBox value={p.arguments} maxHeight={92} />
                          </>
                        )}
                        {baseEt === 'tool_result' && (
                          <>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11 }}>
                              <Text code>{p.name}</Text>
                              <Tag
                                color={p.status === 'ok' ? 'green' : 'red'}
                                style={{ margin: 0, fontSize: 10, lineHeight: '15px', paddingInline: 5 }}
                              >
                                {p.status}
                              </Tag>
                              <Text type="secondary" style={{ fontSize: 10 }}>{p.latency_ms}ms</Text>
                              {p.err_code && <Tag color="red" style={{ margin: 0, fontSize: 10 }}>{p.err_code}</Tag>}
                            </div>
                            <CodeBox value={p.result} maxHeight={104} />
                          </>
                        )}
                        {baseEt === 'step_result' && (
                          <Text type="secondary" style={{ fontSize: 11, overflowWrap: 'anywhere' }}>
                            {summarize(p.value)}
                          </Text>
                        )}
                        {baseEt === 'citation' && (
                          <div style={{ fontSize: 11 }}>
                            <Tag color="cyan" style={{ marginInlineEnd: 6, fontSize: 10 }}>[{p.index}]</Tag>
                            <span>{p.title}</span>
                            <Text type="secondary" style={{ fontSize: 10 }}> ({p.score})</Text>
                          </div>
                        )}
                        {baseEt === 'approval_required' && (
                          <Tag color="warning" style={{ fontSize: 10 }}>等待 Admin 审批</Tag>
                        )}
                        {baseEt === 'approval_result' && (
                          <Tag color="success" style={{ fontSize: 10 }}>决策：{p.decision} · {p.decided_by}</Tag>
                        )}
                        {baseEt === 'handoff' && (
                          <Text type="secondary" style={{ fontSize: 11 }}>
                            {p.from_mode} → {p.to_mode}：{p.reason}
                          </Text>
                        )}
                        {baseEt === 'fallback' && (
                          <Text style={{ fontSize: 11, color: COLORS.approval }}>{p.reason}</Text>
                        )}
                        {baseEt === 'error' && (
                          <Text style={{ fontSize: 11, color: COLORS.danger }}>{p.message}</Text>
                        )}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}

            {citations.length > 0 && (
              <div style={{ marginTop: 14, paddingTop: 10, borderTop: `1px solid ${COLORS.border}` }}>
                <Text strong style={{ fontSize: 12 }}>引用来源 ({citations.length})</Text>
                {citations.map((c, i) => (
                  <div
                    key={i}
                    style={{
                      marginTop: 8, padding: '7px 8px', borderRadius: 6,
                      background: '#12151c', border: `1px solid ${COLORS.border}`, fontSize: 11,
                    }}
                  >
                    <div style={{ lineHeight: 1.5 }}>
                      <Tag color="cyan" style={{ marginInlineEnd: 6, fontSize: 10 }}>[{i + 1}]</Tag>
                      {c.title}
                    </div>
                    <div style={{
                      color: COLORS.muted, marginTop: 4, overflow: 'hidden',
                      textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                    }}>
                      {c.source_uri}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </Card>
      )}
    </div>
  )
}

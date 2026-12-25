import React, { createContext, useCallback, useContext, useEffect, useState } from 'react'
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import {
  Alert, Badge, Button, ConfigProvider, Drawer, Empty, Layout, Menu, Modal, Select, Space, Tag, Typography, message,
} from 'antd'
import {
  ApiOutlined, AuditOutlined, BarChartOutlined, BookOutlined, CheckCircleOutlined,
  CloseCircleOutlined, DatabaseOutlined, ExperimentOutlined, FileSearchOutlined,
  LogoutOutlined, MessageOutlined, SearchOutlined, SettingOutlined, ShoppingOutlined,
  ThunderboltOutlined, FileDoneOutlined, UserOutlined,
} from '@ant-design/icons'
import { api, clearSession, getUser, setSession, type UserInfo } from './api/client'
import { theme, COLORS } from './theme'
import LoginPage from './pages/Login'
import ChatPage from './pages/Chat'
import ApprovalsPage from './pages/Approvals'
import EvalDashboard from './pages/EvalDashboard'
import DashboardPage from './pages/Dashboard'
import KnowledgePage from './pages/Knowledge'
import RetrievalTestPage from './pages/RetrievalTest'
import RagEvalPage from './pages/RagEval'
import CustomersPage from './pages/Customers'
import TicketsPage from './pages/Tickets'

const { Sider, Header, Content } = Layout
const { Text } = Typography

export interface PendingApproval {
  approval_id: string
  action: string
  tool_name: string
  reason: string
  args: Record<string, any>
  trace_id?: string
  thread_id?: string
}

interface AuthCtx {
  user: UserInfo | null
  login: (token: string, user: UserInfo) => void
  logout: () => void
}
interface ApprovalCtx {
  pending: PendingApproval | null
  setPending: (a: PendingApproval | null) => void
  refreshCount: () => void
  count: number
}

const AuthContext = createContext<AuthCtx>({ user: null, login: () => {}, logout: () => {} })
const ApprovalContext = createContext<ApprovalCtx>({
  pending: null, setPending: () => {}, refreshCount: () => {}, count: 0,
})
export const useAuth = () => useContext(AuthContext)
export const useApproval = () => useContext(ApprovalContext)

const MODE_OPTIONS = [
  { value: 'auto', label: 'Auto（选择器）' },
  { value: 'workflow', label: 'Workflow' },
  { value: 'plan_execute', label: 'Plan-and-Execute' },
  { value: 'react', label: 'ReAct' },
  { value: 'supervisor', label: 'Supervisor' },
]

function RequireAuth({ children, adminOnly = false }: { children: React.ReactNode; adminOnly?: boolean }) {
  const { user } = useAuth()
  if (!user) return <Navigate to="/login" replace />
  if (adminOnly && user.role !== 'admin') {
    return (
      <div style={{ padding: 48 }}>
        <Alert
          type="error"
          showIcon
          message="403 · 权限不足"
          description="该页面仅限 Admin 角色访问。前端隐藏入口只是体验层，后端网关同时强制校验 scope。"
        />
      </div>
    )
  }
  return <>{children}</>
}

function GlobalApprovalDrawer() {
  const { pending, setPending, refreshCount } = useApproval()
  const [submitting, setSubmitting] = useState(false)
  const [note, setNote] = useState('')
  const [editVisible, setEditVisible] = useState(false)
  const [editJson, setEditJson] = useState('')

  const decide = async (decision: 'approve' | 'reject') => {
    if (!pending) return
    if (!pending.approval_id) {
      message.error('缺少 approval_id，请前往「人审待办」页面处理该审批单')
      return
    }
    setSubmitting(true)
    try {
      const res = await api(`/api/approvals/decide?approval_id=${encodeURIComponent(pending.approval_id)}`, {
        method: 'POST',
        body: JSON.stringify({ decision, note }),
      })
      message.success(decision === 'approve' ? '已批准，写操作从 checkpoint 恢复执行' : '已驳回，未执行写操作')
      setPending(null)
      setNote('')
      refreshCount()
      window.dispatchEvent(new CustomEvent('agenthub:approval-resolved', {
        detail: {
          decision,
          thread_id: res?.thread_id || pending.thread_id || '',
          session_id: res?.session_id || '',
        },
      }))
    } catch (e: any) {
      message.error(e.message)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Drawer
      open={Boolean(pending)}
      onClose={() => setPending(null)}
      title={
        <Space>
          <AlertOutlinedIcon />
          <span>人审待办 · 写操作需授权</span>
          <Tag color="warning">Admin</Tag>
        </Space>
      }
      width={460}
      maskClosable={false}
      footer={
        <Space style={{ width: '100%', justifyContent: 'flex-end' }}>
          <Button danger loading={submitting} onClick={() => decide('reject')} icon={<CloseCircleOutlined />}>
            驳回
          </Button>
          <Button onClick={() => { setEditJson(JSON.stringify(pending?.args || {}, null, 2)); setEditVisible(true) }}>
            改参数
          </Button>
          <Button type="primary" loading={submitting} onClick={() => decide('approve')} icon={<CheckCircleOutlined />}>
            批准
          </Button>
        </Space>
      }
    >
      {pending && (
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          <Alert type="warning" showIcon message={pending.reason} />
          <div><Text type="secondary">动作：</Text><Text code>{pending.action}</Text></div>
          <div><Text type="secondary">工具：</Text><Text code>{pending.tool_name}</Text></div>
          <div><Text type="secondary">trace_id：</Text><Text code>{pending.trace_id || '-'}</Text></div>
          <div>
            <Text type="secondary">调用参数：</Text>
            <pre style={{
              background: COLORS.bg, border: `1px solid ${COLORS.border}`, borderRadius: 8,
              padding: 12, fontSize: 12, overflow: 'auto', maxHeight: 260,
            }}>{JSON.stringify(pending.args, null, 2)}</pre>
          </div>
          <div>
            <Text type="secondary">审批意见：</Text>
            <textarea
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="可选，记录决策理由（审计留痕）"
              style={{
                width: '100%', marginTop: 6, padding: 8, background: COLORS.bg,
                color: COLORS.text, border: `1px solid ${COLORS.border}`, borderRadius: 6,
              }}
              rows={3}
            />
          </div>
        </Space>
      )}
      <Modal
        open={editVisible}
        title="改参数后批准（JSON）"
        onCancel={() => setEditVisible(false)}
        onOk={async () => {
          try {
            const parsed = JSON.parse(editJson)
            if (pending) setPending({ ...pending, args: parsed })
            setEditVisible(false)
            message.success('参数已更新，点击「批准」后生效')
          } catch {
            message.error('JSON 格式不合法')
          }
        }}
      >
        <textarea
          value={editJson}
          onChange={(e) => setEditJson(e.target.value)}
          style={{
            width: '100%', minHeight: 260, background: COLORS.bg, color: COLORS.text,
            border: `1px solid ${COLORS.border}`, borderRadius: 6, padding: 10, fontFamily: 'monospace',
          }}
        />
      </Modal>
    </Drawer>
  )
}

function AlertOutlinedIcon() {
  return <ExperimentOutlined style={{ color: COLORS.approval }} />
}

function Shell() {
  const { user, logout } = useAuth()
  const { setPending, count, refreshCount } = useApproval()
  const location = useLocation()
  const navigate = useNavigate()
  const [health, setHealth] = useState<'ok' | 'down'>('down')
  const [mode, setMode] = useState('auto')

  useEffect(() => {
    api('/health').then(() => setHealth('ok')).catch(() => setHealth('down'))
    refreshCount()
  }, [refreshCount])

  // 全局人审浮层：任意页面收到 approval_required 均弹出
  useEffect(() => {
    const handler = (e: Event) => {
      const detail = (e as CustomEvent).detail
      if (detail?.eventType === 'approval_required') {
        setPending(detail)
        refreshCount()
      }
    }
    window.addEventListener('agenthub:approval', handler)
    return () => window.removeEventListener('agenthub:approval', handler)
  }, [setPending, refreshCount])

  const menuItems = [
    {
      key: 'platform', type: 'group' as const, label: '平台',
      children: [
        { key: '/chat', icon: <MessageOutlined />, label: '对话工作台' },
        { key: '/approvals', icon: <AuditOutlined />, label: <Badge count={count} size="small" offset={[10, 0]}>人审待办</Badge> },
        { key: '/eval', icon: <BarChartOutlined />, label: '评测中心' },
        { key: '/dashboard', icon: <ThunderboltOutlined />, label: '运营看板' },
      ],
    },
    {
      key: 'business', type: 'group' as const, label: '业务',
      children: [
        { key: '/knowledge', icon: <BookOutlined />, label: '知识库' },
        { key: '/retrieval', icon: <SearchOutlined />, label: '检索调试' },
        { key: '/rag-eval', icon: <FileSearchOutlined />, label: '召回评测' },
        { key: '/customers', icon: <ShoppingOutlined />, label: '客户视图' },
        { key: '/tickets', icon: <FileDoneOutlined />, label: '跟进工单' },
      ],
    },
    {
      key: 'manage', type: 'group' as const, label: '管理',
      children: [
        { key: '/audit', icon: <SettingOutlined />, label: '审计日志' },
      ],
    },
  ].filter((g) => g.key !== 'manage' || user?.role === 'admin')

  const titleMap: Record<string, string> = {
    '/chat': '对话工作台', '/approvals': '人审待办', '/eval': '评测中心',
    '/dashboard': '运营看板', '/knowledge': '知识库', '/retrieval': '检索调试',
    '/rag-eval': '召回评测', '/customers': '客户视图', '/tickets': '跟进工单', '/audit': '审计日志',
  }

  return (
    <Layout style={{ height: '100vh', overflow: 'hidden', background: COLORS.bg }}>
      <Sider
        width={220}
        style={{
          borderRight: `1px solid ${COLORS.border}`, height: '100vh', overflow: 'hidden',
          display: 'flex', flexDirection: 'column',
        }}
      >
        <div style={{
          height: 56, flex: 'none', display: 'flex', alignItems: 'center', gap: 10, padding: '0 18px',
          borderBottom: `1px solid ${COLORS.border}`,
        }}>
          <div style={{
            width: 28, height: 28, borderRadius: 7, background: COLORS.primary,
            display: 'grid', placeItems: 'center', fontWeight: 700, color: '#fff',
          }}>A</div>
          <div>
            <div style={{ fontWeight: 700, fontSize: 15, letterSpacing: 0.3 }}>AgentHub</div>
            <div style={{ fontSize: 10, color: COLORS.muted }}>企业内部智能体平台</div>
          </div>
        </div>
        <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', paddingTop: 8 }}>
          <Menu
            theme="dark"
            mode="inline"
            selectedKeys={[location.pathname]}
            items={menuItems}
            onClick={({ key }) => navigate(key)}
            style={{ borderInlineEnd: 'none' }}
          />
        </div>
        <div style={{
          flex: 'none', padding: '12px 16px',
          borderTop: `1px solid ${COLORS.border}`, display: 'flex', alignItems: 'center', gap: 10,
        }}>
          <UserOutlined style={{ color: COLORS.primary }} />
          <div style={{ flex: 1, overflow: 'hidden' }}>
            <div style={{ fontSize: 12, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{user?.display_name}</div>
            <div style={{ fontSize: 11, color: COLORS.muted, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{user?.role === 'admin' ? 'Admin · 全区域' : `User · ${user?.dept}`}</div>
          </div>
          <Button type="text" size="small" icon={<LogoutOutlined />} onClick={logout} />
        </div>
      </Sider>
      <Layout style={{ height: '100vh', overflow: 'hidden' }}>
        <Header style={{
          flex: 'none', borderBottom: `1px solid ${COLORS.border}`, display: 'flex', alignItems: 'center',
          justifyContent: 'space-between', padding: '0 24px',
        }}>
          <Space>
            <Text type="secondary">AgentHub /</Text>
            <Text strong>{titleMap[location.pathname] || 'Console'}</Text>
            <Tag color="blue" style={{ marginInlineStart: 8 }}>DEV</Tag>
          </Space>
          <Space size="middle">
            <Select value={mode} onChange={setMode} options={MODE_OPTIONS} size="small" style={{ width: 170 }} />
            <Space size={4}>
              <span style={{
                width: 8, height: 8, borderRadius: 8,
                background: health === 'ok' ? COLORS.success : COLORS.danger,
              }} />
              <Text style={{ fontSize: 12 }}>{health === 'ok' ? 'API 正常' : 'API 离线'}</Text>
            </Space>
            <Tag icon={<ApiOutlined />} color="cyan">OpsSentry</Tag>
          </Space>
        </Header>
        <Content style={{
          flex: 1, minHeight: 0, overflow: 'hidden', padding: '16px 20px',
        }}>
          <div style={{ height: '100%', maxWidth: 1600, margin: '0 auto', overflow: 'auto' }}>
            <Routes>
              <Route path="/chat" element={<ChatPage defaultMode={mode} />} />
              <Route path="/approvals" element={<RequireAuth adminOnly><ApprovalsPage /></RequireAuth>} />
              <Route path="/eval" element={<EvalDashboard />} />
              <Route path="/dashboard" element={<DashboardPage />} />
              <Route path="/knowledge" element={<KnowledgePage />} />
              <Route path="/retrieval" element={<RetrievalTestPage />} />
              <Route path="/rag-eval" element={<RagEvalPage />} />
              <Route path="/customers" element={<CustomersPage />} />
              <Route path="/tickets" element={<TicketsPage />} />
              <Route path="/audit" element={<RequireAuth adminOnly><AuditPage /></RequireAuth>} />
              <Route path="*" element={<Navigate to="/chat" replace />} />
            </Routes>
          </div>
        </Content>
      </Layout>
      <GlobalApprovalDrawer />
    </Layout>
  )
}

function AuditPage() {
  const [data, setData] = useState<any[]>([])
  const [error, setError] = useState('')
  useEffect(() => {
    api('/api/audit').then((r) => setData(r.items || [])).catch((e) => setError(e.message))
  }, [])
  return (
    <div>
      <h2>审计日志（Admin）</h2>
      {error && <Alert type="error" message={error} showIcon />}
      {!error && data.length === 0 && <Empty description="暂无审计记录" />}
      <pre style={{
        background: COLORS.panel, border: `1px solid ${COLORS.border}`, borderRadius: 8, padding: 16,
        fontSize: 12, overflow: 'auto', maxHeight: 620,
      }}>{JSON.stringify(data, null, 2)}</pre>
    </div>
  )
}

export default function App() {
  const [user, setUser] = useState<UserInfo | null>(getUser())
  const [pending, setPending] = useState<PendingApproval | null>(null)
  const [count, setCount] = useState(0)

  const login = useCallback((token: string, info: UserInfo) => {
    setSession(token, info)
    setUser(info)
  }, [])
  const logout = useCallback(() => {
    clearSession()
    setUser(null)
  }, [])
  const refreshCount = useCallback(async () => {
    if (!getUser() || getUser()?.role !== 'admin') { setCount(0); return }
    try {
      const r = await api('/api/approvals')
      setCount((r.items || []).length)
    } catch { /* ignore */ }
  }, [])

  return (
    <ConfigProvider theme={theme}>
      <AuthContext.Provider value={{ user, login, logout }}>
        <ApprovalContext.Provider value={{ pending, setPending, refreshCount, count }}>
          <BrowserRouter>
            <Routes>
              <Route path="/login" element={user ? <Navigate to="/chat" replace /> : <LoginPage />} />
              <Route path="/*" element={<RequireAuth><Shell /></RequireAuth>} />
            </Routes>
          </BrowserRouter>
        </ApprovalContext.Provider>
      </AuthContext.Provider>
    </ConfigProvider>
  )
}

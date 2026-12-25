import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Alert, Button, Card, Form, Input, Space, Tag, Typography } from 'antd'
import { LockOutlined, UserOutlined } from '@ant-design/icons'
import { api } from '../api/client'
import { useAuth } from '../App'
import { COLORS } from '../theme'

const { Title, Paragraph, Text } = Typography

export default function LoginPage() {
  const { login } = useAuth()
  const navigate = useNavigate()
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  const submit = async (values: { username: string; password: string }) => {
    setLoading(true)
    setError('')
    try {
      const res = await api<{ access_token: string; user: any }>('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({
          username: values.username.trim(),
          password: values.password.trim(),
        }),
      })
      login(res.access_token, res.user)
      navigate('/chat')
    } catch (e: any) {
      setError(e.message)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div style={{
      minHeight: '100vh', display: 'grid', gridTemplateColumns: '1fr 480px',
      background: COLORS.bg,
    }}>
      <div style={{
        padding: '72px 80px', display: 'flex', flexDirection: 'column', justifyContent: 'center',
        background: 'radial-gradient(circle at 20% 20%, #17243d 0%, #0f1115 60%)',
        borderRight: `1px solid ${COLORS.border}`,
      }}>
        <Space>
          <div style={{
            width: 40, height: 40, borderRadius: 10, background: COLORS.primary,
            display: 'grid', placeItems: 'center', fontWeight: 800, fontSize: 20, color: '#fff',
          }}>A</div>
          <div>
            <Title level={3} style={{ margin: 0 }}>AgentHub</Title>
            <Text type="secondary">企业内部智能体平台</Text>
          </div>
        </Space>
        <Title level={1} style={{ marginTop: 48, maxWidth: 620, lineHeight: 1.25 }}>
          把 LLM 的不确定性<br />关进工程笼子里
        </Title>
        <Paragraph style={{ color: COLORS.muted, fontSize: 16, maxWidth: 580, marginTop: 16 }}>
          编排 + 工具 + 权限 + 评测的企业级 Agent 运行时。首个业务闭环「运营哨兵 OpsSentry」跑通
          模糊需求 → 任务拆解 → 查数据 → 查知识库 → 调内部系统 → 落工单 → 通知人 全链路。
        </Paragraph>
        <Space wrap style={{ marginTop: 24 }}>
          {['LangGraph 状态机', '双层 RBAC', '混合检索 RAG', '人审 Checkpoint', '6 维评测门禁', 'MCP 暴露'].map((t) => (
            <Tag key={t} color="blue" style={{ padding: '4px 10px' }}>{t}</Tag>
          ))}
        </Space>
      </div>
      <div style={{ display: 'grid', placeItems: 'center', padding: 32 }}>
        <Card style={{ width: '100%', maxWidth: 400, borderColor: COLORS.border }}>
          <Title level={4} style={{ marginBottom: 4 }}>登录 AgentHub Console</Title>
          <Paragraph type="secondary" style={{ fontSize: 12 }}>JWT 认证 · 双角色（User / Admin）</Paragraph>
          {error && <Alert type="error" message={error} showIcon style={{ marginBottom: 16 }} />}
          <Form layout="vertical" onFinish={submit} initialValues={{ username: 'zhangwei', password: 'agenthub123' }}>
            <Form.Item name="username" label="账号" rules={[{ required: true }]}>
              <Input prefix={<UserOutlined />} size="large" placeholder="用户名" autoComplete="username" />
            </Form.Item>
            <Form.Item name="password" label="密码" rules={[{ required: true }]}>
              <Input.Password prefix={<LockOutlined />} size="large" placeholder="密码" autoComplete="current-password" />
            </Form.Item>
            <Button type="primary" htmlType="submit" size="large" block loading={loading}>
              登录
            </Button>
          </Form>
          <div style={{
            marginTop: 20, padding: 12, borderRadius: 8, background: COLORS.bg,
            border: `1px solid ${COLORS.border}`, fontSize: 12, lineHeight: 1.9,
          }}>
            <div><Text type="secondary">演示账号：</Text></div>
            <div><Text code>zhangwei / agenthub123</Text> <Tag>User · 华南</Tag></div>
            <div><Text code>admin / admin123</Text> <Tag color="gold">Admin · 全区域</Tag></div>
            <div><Text type="secondary">写操作需 Admin 人审放行</Text></div>
          </div>
        </Card>
      </div>
    </div>
  )
}

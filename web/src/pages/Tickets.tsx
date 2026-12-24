import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Card, Col, Empty, Row, Space, Table, Tabs, Tag, Typography, message } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { api } from '../api/client'
import { COLORS } from '../theme'
import { useAuth } from '../App'

const { Text } = Typography
const COLUMNS = ['Pending', 'Processing', 'Done']

export default function TicketsPage() {
  const { user } = useAuth()
  const [rows, setRows] = useState<any[]>([])
  const [view, setView] = useState<'board' | 'table'>('board')
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    try {
      const r = await api('/api/tickets?limit=100')
      setRows(r.items || [])
    } catch (e: any) { setError(e.message) }
  }, [])
  useEffect(() => { load() }, [load])

  const move = async (id: string, status: string) => {
    try {
      await api(`/api/tickets/${id}/status`, { method: 'PUT', body: JSON.stringify({ status }) })
      message.success(`工单状态流转 → ${status}`)
      load()
    } catch (e: any) { message.error(e.message) }
  }

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <div>
          <h2 style={{ margin: 0 }}>跟进工单</h2>
          <Text type="secondary">状态机 Pending → Processing → Done；写操作带幂等键，仅 Admin 可流转状态</Text>
        </div>
        <Space>
          <Button size="small" icon={<ReloadOutlined />} onClick={load}>刷新</Button>
          <Tabs
            size="small"
            activeKey={view}
            onChange={(k) => setView(k as any)}
            items={[{ key: 'board', label: '看板' }, { key: 'table', label: '表格' }]}
          />
        </Space>
      </div>
      {error && <Alert type="error" message={error} showIcon />}
      {view === 'board' ? (
        <Row gutter={12}>
          {COLUMNS.map((status) => {
            const list = rows.filter((r) => r.status === status)
            return (
              <Col xs={24} md={8} key={status}>
                <Card size="small" title={<Space><Tag color={status === 'Done' ? 'success' : status === 'Processing' ? 'blue' : 'warning'}>{status}</Tag><Text type="secondary">{list.length}</Text></Space>}
                  bodyStyle={{ minHeight: 340 }}>
                  {list.length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="无工单" />}
                  {list.map((t) => (
                    <div key={t.ticket_id} style={{
                      padding: 10, marginBottom: 8, borderRadius: 8,
                      background: COLORS.bg, border: `1px solid ${COLORS.border}`,
                    }}>
                      <div style={{ fontSize: 12, fontWeight: 600 }}>{t.title}</div>
                      <div style={{ fontSize: 11, color: COLORS.muted, marginTop: 4 }}>
                        {t.priority} · {t.region} · 负责人 {t.assignee}
                      </div>
                      <div style={{ fontSize: 10, color: COLORS.muted, marginTop: 4 }}><Text code>{t.ticket_id.slice(0, 8)}</Text> · {t.created_at?.slice(5, 19)}</div>
                      {user?.role === 'admin' && status !== 'Done' && (
                        <Button size="small" type="link" style={{ padding: 0, marginTop: 6 }}
                          onClick={() => move(t.ticket_id, status === 'Pending' ? 'Processing' : 'Done')}>
                          流转至 {status === 'Pending' ? 'Processing' : 'Done'} →
                        </Button>
                      )}
                    </div>
                  ))}
                </Card>
              </Col>
            )
          })}
        </Row>
      ) : (
        <Card size="small">
          <Table rowKey="ticket_id" size="small" dataSource={rows}
            columns={[
              { title: '标题', dataIndex: 'title', ellipsis: true },
              { title: '状态', dataIndex: 'status', render: (v) => <Tag color={v === 'Done' ? 'success' : v === 'Processing' ? 'blue' : 'warning'}>{v}</Tag> },
              { title: '优先级', dataIndex: 'priority' },
              { title: '区域', dataIndex: 'region' },
              { title: '负责人', dataIndex: 'assignee' },
              { title: '创建时间', dataIndex: 'created_at', render: (v) => String(v).slice(5, 19) },
            ]}
          />
        </Card>
      )}
    </Space>
  )
}

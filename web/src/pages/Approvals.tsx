import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Card, Col, Descriptions, Empty, Input, Row, Space, Table, Tabs, Tag, Typography, message } from 'antd'
import { CheckCircleOutlined, CloseCircleOutlined, ReloadOutlined } from '@ant-design/icons'
import { api } from '../api/client'
import { COLORS } from '../theme'
import { useApproval } from '../App'

const { Text } = Typography

export default function ApprovalsPage() {
  const { refreshCount } = useApproval()
  const [pending, setPending] = useState<any[]>([])
  const [decided, setDecided] = useState<any[]>([])
  const [selected, setSelected] = useState<any>(null)
  const [note, setNote] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setError('')
    try {
      const [p, a, r, c] = await Promise.all([
        api('/api/approvals?status=pending'),
        api('/api/approvals?status=approved'),
        api('/api/approvals?status=rejected'),
        api('/api/approvals?status=cancelled'),
      ])
      setPending(p.items || [])
      setDecided([...(a.items || []), ...(r.items || []), ...(c.items || [])])
    } catch (e: any) { setError(e.message) }
  }, [])

  useEffect(() => { load() }, [load])

  const decide = async (decision: 'approve' | 'reject') => {
    if (!selected) return
    setLoading(true)
    try {
      const res = await api(`/api/approvals/decide?approval_id=${encodeURIComponent(selected.approval_id)}`, {
        method: 'POST',
        body: JSON.stringify({ decision, note }),
      })
      message.success(`已${decision === 'approve' ? '批准' : '驳回'}，checkpoint 恢复事件 ${res.events?.length || 0} 条`)
      setNote('')
      setSelected(null)
      load()
      refreshCount()
    } catch (e: any) { message.error(e.message) } finally { setLoading(false) }
  }

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <div>
          <h2 style={{ margin: 0 }}>人审待办</h2>
          <Text type="secondary">敏感写操作暂停于 checkpoint，Admin 决策后从 MySQL 恢复执行</Text>
        </div>
        <Button icon={<ReloadOutlined />} onClick={load}>刷新</Button>
      </div>
      {error && <Alert type="error" message={error} showIcon />}
      <Row gutter={12}>
        <Col xs={24} lg={10}>
          <Card size="small">
            <Tabs
              items={[
                {
                  key: 'pending', label: `待决 (${pending.length})`,
                  children: pending.length ? (
                    <Table
                      rowKey="approval_id"
                      size="small"
                      pagination={false}
                      dataSource={pending}
                      onRow={(r) => ({ onClick: () => setSelected(r) })}
                      rowSelection={{ type: 'radio', selectedRowKeys: selected ? [selected.approval_id] : [], onChange: (keys) => setSelected(pending.find((p) => p.approval_id === keys[0]) || null) }}
                      columns={[
                        { title: '动作', dataIndex: 'action', render: (v) => <Tag color="warning">{v}</Tag> },
                        { title: '工具', dataIndex: 'tool_name' },
                        { title: '时间', dataIndex: 'created_at', render: (v) => String(v).slice(5, 19) },
                      ]}
                    />
                  ) : <Empty description="暂无待决审批" />,
                },
                {
                  key: 'decided', label: `已决 (${decided.length})`,
                  children: <Table
                    rowKey="approval_id"
                    size="small"
                    pagination={false}
                    dataSource={decided}
                    onRow={(r) => ({ onClick: () => setSelected(r) })}
                    columns={[
                      { title: '动作', dataIndex: 'action' },
                      { title: '状态', dataIndex: 'status', render: (v) => (
                        <Tag color={v === 'approved' ? 'success' : v === 'cancelled' ? 'default' : 'error'}>
                          {v === 'approved' ? '已批准' : v === 'cancelled' ? '已撤回' : '已驳回'}
                        </Tag>
                      ) },
                      { title: '决策人', dataIndex: 'decision_by' },
                    ]}
                  />,
                },
              ]}
            />
          </Card>
        </Col>
        <Col xs={24} lg={14}>
          <Card size="small" title="审批详情" extra={selected ? <Tag color="warning">风险：高</Tag> : null}>
            {!selected ? (
              <Empty description="从左侧选择一条审批单" />
            ) : (
              <Space direction="vertical" size="middle" style={{ width: '100%' }}>
                <Alert type="warning" showIcon message={selected.reason} />
                <Descriptions size="small" column={2} bordered>
                  <Descriptions.Item label="审批 ID">{selected.approval_id}</Descriptions.Item>
                  <Descriptions.Item label="工具">{selected.tool_name}</Descriptions.Item>
                  <Descriptions.Item label="trace_id">{selected.trace_id}</Descriptions.Item>
                  <Descriptions.Item label="状态">{selected.status}</Descriptions.Item>
                  <Descriptions.Item label="决策人">{selected.decision_by || '-'}</Descriptions.Item>
                  <Descriptions.Item label="决策意见">{selected.decision_note || '-'}</Descriptions.Item>
                </Descriptions>
                <div>
                  <Text type="secondary">调用参数（JSON）：</Text>
                  <pre style={{
                    marginTop: 6, padding: 12, background: COLORS.bg, borderRadius: 8,
                    border: `1px solid ${COLORS.border}`, fontSize: 12, overflow: 'auto', maxHeight: 300,
                  }}>{JSON.stringify(selected.args, null, 2)}</pre>
                </div>
                {selected.status === 'pending' && (
                  <>
                    <Input.TextArea
                      value={note} onChange={(e) => setNote(e.target.value)}
                      placeholder="审批意见（写入审计日志）" rows={2}
                      style={{ background: COLORS.bg, color: COLORS.text, borderColor: COLORS.border }}
                    />
                    <Space>
                      <Button danger icon={<CloseCircleOutlined />} loading={loading} onClick={() => decide('reject')}>驳回</Button>
                      <Button type="primary" icon={<CheckCircleOutlined />} loading={loading} onClick={() => decide('approve')}>批准并恢复执行</Button>
                    </Space>
                  </>
                )}
              </Space>
            )}
          </Card>
        </Col>
      </Row>
    </Space>
  )
}

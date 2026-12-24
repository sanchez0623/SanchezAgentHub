import { useEffect, useState } from 'react'
import { Alert, Button, Card, Space, Table, Tag, Typography, message } from 'antd'
import { PlayCircleOutlined } from '@ant-design/icons'
import { api } from '../api/client'

const { Text } = Typography

export default function RagEvalPage() {
  const [res, setRes] = useState<any>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const run = async () => {
    setLoading(true)
    setError('')
    try {
      const r = await api('/api/kb/eval', { method: 'POST', body: JSON.stringify({}) })
      setRes(r.results)
      message.success('召回策略对比完成')
    } catch (e: any) { setError(e.message) } finally { setLoading(false) }
  }

  useEffect(() => { run() }, [])

  const data = res
    ? Object.entries(res).map(([strategy, s]: [string, any]) => ({ strategy, ...s }))
    : []

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <div>
          <h2 style={{ margin: 0 }}>召回评测 · RAG 策略 A/B</h2>
          <Text type="secondary">对比纯向量 / 混合 / 混合+rerank 的 Recall@5、MRR 与引用覆盖率，结论写入 ADR</Text>
        </div>
        <Button type="primary" icon={<PlayCircleOutlined />} loading={loading} onClick={run}>运行评测</Button>
      </div>
      {error && <Alert type="error" message={error} showIcon />}
      <Card size="small">
        <Table rowKey="strategy" pagination={false} dataSource={data}
          columns={[
            { title: '检索策略', dataIndex: 'strategy', render: (v) => <Tag color={v === 'hybrid_rerank' ? 'success' : 'blue'}>{v}</Tag> },
            { title: 'Recall@5', dataIndex: 'Recall@5', align: 'right' },
            { title: 'MRR', dataIndex: 'MRR', align: 'right' },
            { title: '引用覆盖率', dataIndex: 'citation_coverage', align: 'right' },
          ]}
        />
      </Card>
      <Card size="small" title="固定评测查询集">
        <Table rowKey="query" size="small" pagination={false}
          dataSource={[
            { query: '华南区退款率异常上涨 SOP', expected: 'sop-refund-surge-huanan' },
            { query: '物流破损批量赔付流程', expected: 'sop-logistics-damage' },
            { query: '工单状态机和通知规范', expected: 'sop-ticket-escalation' },
            { query: '全区域退款率通用规范', expected: 'sop-refund-general' },
            { query: '量子纠缠实验验证（应拒答）', expected: '__none__' },
          ]}
          columns={[
            { title: '查询', dataIndex: 'query' },
            { title: '期望命中 doc_id', dataIndex: 'expected', render: (v) => <Text code>{v}</Text> },
          ]}
        />
      </Card>
    </Space>
  )
}

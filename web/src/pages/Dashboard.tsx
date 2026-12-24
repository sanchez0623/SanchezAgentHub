import { useEffect, useState } from 'react'
import { Alert, Card, Col, Empty, Progress, Row, Space, Statistic, Table, Tag, Typography } from 'antd'
import { ArrowDownOutlined, ArrowUpOutlined, WarningOutlined } from '@ant-design/icons'
import { api } from '../api/client'
import { COLORS } from '../theme'

const { Text } = Typography

export default function DashboardPage() {
  const [m, setM] = useState<any>(null)
  const [matrix, setMatrix] = useState<any[]>([])
  const [error, setError] = useState('')

  useEffect(() => {
    Promise.all([api('/api/metrics/overview'), api('/api/metrics/model-matrix')])
      .then(([o, mm]) => { setM(o); setMatrix(mm.items || []) })
      .catch((e) => setError(e.message))
  }, [])

  if (error) return <Alert type="error" message={error} showIcon />
  if (!m) return <Card loading />

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div>
        <h2 style={{ margin: 0 }}>运营看板 · SLO 与成本</h2>
        <Text type="secondary">P95 / 单次成本 / 评测综合分 / 缓存命中率 / 死信率（缓存后端：{m.cache_backend}）</Text>
      </div>
      <Row gutter={12}>
        <Col xs={24} md={8}>
          <Card size="small">
            <Statistic title="P95 延迟" value={m.p95_latency_ms} suffix="ms" valueStyle={{ color: m.p95_latency_ms < 8000 ? COLORS.success : COLORS.danger }} />
            <Text type="secondary" style={{ fontSize: 11 }}>SLO 目标 &lt; 8000ms · 平均 {m.avg_latency_ms}ms</Text>
          </Card>
        </Col>
        <Col xs={24} md={8}>
          <Card size="small">
            <Statistic title="单任务 Token 成本" value={m.avg_cost_cny} precision={5} prefix="¥" />
            <Text type="secondary" style={{ fontSize: 11 }}>离线确定性规划器成本为 ¥0；换模型只改配置</Text>
          </Card>
        </Col>
        <Col xs={24} md={8}>
          <Card size="small">
            <Statistic title="评测综合分" value={m.eval_overall_score ?? '-'} precision={3} />
            <Text type="secondary" style={{ fontSize: 11 }}>基线门禁 ≥ 0.85 · 引用覆盖率 {m.citation_coverage}</Text>
          </Card>
        </Col>
      </Row>
      <Row gutter={12}>
        <Col xs={24} md={12}>
          <Card size="small" title="任务质量与治理">
            <Space direction="vertical" style={{ width: '100%' }} size={10}>
              {[
                ['工具调用成功率', m.tool_success_rate],
                ['引用覆盖率', m.citation_coverage],
                ['拒答准确率', m.refusal_accuracy],
                ['语义缓存命中率', m.semantic_cache_hit_rate],
                ['工具幂等缓存命中率', m.tool_idempotency_cache_hit_rate],
                ['降级/死信率', m.dead_letter_rate],
              ].map(([label, val]: any) => (
                <div key={label}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12 }}>
                    <Text>{label}</Text><Text code>{(Number(val) * 100).toFixed(1)}%</Text>
                  </div>
                  <Progress percent={Number(val) * 100} size="small" showInfo={false}
                    strokeColor={label.includes('死信') ? COLORS.approval : COLORS.primary} />
                </div>
              ))}
            </Space>
          </Card>
        </Col>
        <Col xs={24} md={12}>
          <Card size="small" title="工具调用统计（覆盖索引分组）">
            <Table
              rowKey="tool_name" size="small" pagination={false}
              dataSource={m.tool_stats || []}
              columns={[
                { title: '工具', dataIndex: 'tool_name', render: (v) => <Text code>{v}</Text> },
                { title: '调用', dataIndex: 'cnt', align: 'right' },
                { title: '成功', dataIndex: 'ok', align: 'right', render: (v) => <Tag color="success">{v}</Tag> },
                { title: '失败', dataIndex: 'error', align: 'right' },
                { title: '平均耗时', dataIndex: 'avg_ms', align: 'right', render: (v) => `${v}ms` },
              ]}
            />
          </Card>
        </Col>
      </Row>
      <Card size="small" title="Model Router 评测矩阵（新模型上线先跑评测集再灰度 5%）">
        <Table
          rowKey="model" size="small" pagination={false}
          dataSource={matrix}
          columns={[
            { title: '模型', dataIndex: 'model', render: (v) => <Text strong>{v}</Text> },
            { title: '层级', dataIndex: 'tier', render: (v) => <Tag color="blue">{v}</Tag> },
            { title: '任务成功率', dataIndex: 'task_success_rate', align: 'right' },
            { title: '工具参数准确率', dataIndex: 'tool_arg_accuracy', align: 'right' },
            { title: 'P95 延迟(ms)', dataIndex: 'p95_latency_ms', align: 'right' },
            { title: '成本/1K tokens', dataIndex: 'cost_cny_per_1k_tokens', align: 'right', render: (v) => `¥${v}` },
            { title: '灰度比例', dataIndex: 'gray_ratio', align: 'right', render: (v) => `${Number(v) * 100}%` },
          ]}
        />
      </Card>
      {(m.dead_letter_rate > 0 || m.retry_total > 0) && (
        <Alert
          type="warning" showIcon icon={<WarningOutlined />}
          message={`降级/重试告警：累计重试 ${m.retry_total} 次，死信率 ${(m.dead_letter_rate * 100).toFixed(1)}%`}
          description="所有失败分支写入 err_code 与 fallback 事件，trace_id 贯穿全链路，可由人工兜底处理。"
        />
      )}
    </Space>
  )
}

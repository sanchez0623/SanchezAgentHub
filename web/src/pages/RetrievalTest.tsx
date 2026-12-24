import { useState } from 'react'
import { Alert, Button, Card, Col, Input, Row, Space, Switch, Tag, Typography } from 'antd'
import { SearchOutlined } from '@ant-design/icons'
import { api } from '../api/client'
import { COLORS } from '../theme'

const { Text } = Typography

export default function RetrievalTestPage() {
  const [query, setQuery] = useState('华南区退款率异常上涨 SOP')
  const [topK, setTopK] = useState(5)
  const [vector, setVector] = useState(true)
  const [bm25, setBm25] = useState(true)
  const [rerank, setRerank] = useState(true)
  const [res, setRes] = useState<any>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  const run = async () => {
    setLoading(true)
    setError('')
    try {
      const r = await api('/api/kb/search', {
        method: 'POST',
        body: JSON.stringify({
          query, top_k: topK, enable_vector: vector, enable_bm25: bm25, enable_rerank: rerank,
        }),
      })
      setRes(r)
    } catch (e: any) { setError(e.message) } finally { setLoading(false) }
  }

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div>
        <h2 style={{ margin: 0 }}>混合检索调试</h2>
        <Text type="secondary">查询改写 → BM25 + 向量混合召回 → RRF 融合 → rerank → 元数据过滤 → 阈值拒答</Text>
      </div>
      <Card size="small">
        <Space direction="vertical" style={{ width: '100%' }} size={10}>
          <Input.Search
            value={query} onChange={(e) => setQuery(e.target.value)}
            onSearch={run} enterButton={<Button type="primary" icon={<SearchOutlined />} loading={loading}>检索</Button>}
            placeholder="输入业务问题，例如：华南区退款率异常上涨 SOP"
            size="large"
          />
          <Space wrap>
            <Text type="secondary">top_k</Text>
            <InputNumberSmall value={topK} onChange={setTopK} />
            <Text type="secondary" style={{ marginLeft: 12 }}>向量召回</Text><Switch size="small" checked={vector} onChange={setVector} />
            <Text type="secondary" style={{ marginLeft: 12 }}>BM25</Text><Switch size="small" checked={bm25} onChange={setBm25} />
            <Text type="secondary" style={{ marginLeft: 12 }}>Rerank</Text><Switch size="small" checked={rerank} onChange={setRerank} />
          </Space>
        </Space>
      </Card>
      {error && <Alert type="error" message={error} showIcon />}
      {res && (
        <Row gutter={12}>
          <Col xs={24} lg={16}>
            <Card size="small" title={`召回结果 · 策略 ${res.strategy} · 最高分 ${res.recall_details?.top_score ?? '-'}`}>
              {res.refused ? (
                <Alert type="warning" showIcon message="阈值拒答" description={res.refuse_reason} />
              ) : (
                <Space direction="vertical" style={{ width: '100%' }} size={10}>
                  {res.hits.map((h: any, i: number) => (
                    <div key={i} style={{
                      padding: 12, background: COLORS.bg, borderRadius: 8, border: `1px solid ${COLORS.border}`,
                    }}>
                      <Space>
                        <Tag color="cyan">[{i + 1}]</Tag>
                        <Text strong>{h.title}</Text>
                        <Tag color="blue">score {h.score}</Tag>
                        <Tag>{h.dept}</Tag>
                        <Tag color={h.security_level === 'L1' ? 'green' : 'gold'}>{h.security_level}</Tag>
                      </Space>
                      <div style={{ marginTop: 8, fontSize: 12, color: COLORS.muted }}>{h.snippet}</div>
                      <div style={{ marginTop: 6, fontSize: 11, color: COLORS.citation }}>{h.source_uri}</div>
                    </div>
                  ))}
                </Space>
              )}
            </Card>
          </Col>
          <Col xs={24} lg={8}>
            <Card size="small" title="查询改写与候选">
              <pre style={{ background: COLORS.bg, padding: 12, borderRadius: 8, fontSize: 11, border: `1px solid ${COLORS.border}` }}>
                {JSON.stringify(res.recall_details, null, 2)}
              </pre>
            </Card>
          </Col>
        </Row>
      )}
    </Space>
  )
}

function InputNumberSmall({ value, onChange }: { value: number; onChange: (v: number) => void }) {
  return (
    <input
      type="number" min={1} max={10} value={value}
      onChange={(e) => onChange(Math.max(1, Math.min(10, Number(e.target.value) || 1)))}
      style={{
        width: 64, padding: '4px 8px', background: COLORS.bg, color: COLORS.text,
        border: `1px solid ${COLORS.border}`, borderRadius: 6,
      }}
    />
  )
}

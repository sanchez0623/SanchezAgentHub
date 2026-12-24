import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Card, Col, Empty, Input, Row, Space, Table, Tag, Typography, Upload, message } from 'antd'
import { InboxOutlined, ReloadOutlined } from '@ant-design/icons'
import { api } from '../api/client'
import { COLORS } from '../theme'

const { Dragger } = Upload
const { Text } = Typography

export default function KnowledgePage() {
  const [dbs, setDbs] = useState<any[]>([])
  const [selectedKb, setSelectedKb] = useState<string | null>(null)
  const [docs, setDocs] = useState<any[]>([])
  const [chunks, setChunks] = useState<any[]>([])
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setError('')
    try {
      const r = await api('/api/kb/databases')
      setDbs(r.items || [])
      if (!selectedKb && r.items?.length) setSelectedKb(r.items[0].kb_id)
    } catch (e: any) { setError(e.message) }
  }, [selectedKb])

  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (!selectedKb) return
    api('/api/kb/search', {
      method: 'POST', body: JSON.stringify({ query: selectedKb, kb_id: selectedKb, top_k: 10, threshold: 0 }),
    }).then((r) => setChunks(r.hits || [])).catch(() => {})
  }, [selectedKb])

  const uploadProps = {
    name: 'file',
    action: '/api/kb/upload',
    headers: { Authorization: `Bearer ${localStorage.getItem('agenthub_token') || ''}` },
    data: { kb_id: selectedKb || 'ops-sop', dept: 'ALL', security_level: 'L1' },
    onChange(info: any) {
      if (info.file.status === 'done') {
        message.success(`已入库并嵌入：${info.file.response?.chunks || 0} 个父子分片`)
        load()
      } else if (info.file.status === 'error') {
        message.error('上传失败：仅 Admin 可上传，且文件需小于 2MB')
      }
    },
  }

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div>
        <h2 style={{ margin: 0 }}>知识库管理</h2>
        <Text type="secondary">解析 → 父子语义分块 → bge-m3 向量化 → pgvector + 元数据（部门/密级/有效期/来源 URI）</Text>
      </div>
      {error && <Alert type="error" message={error} showIcon />}
      <Row gutter={12}>
        <Col xs={24} md={6}>
          <Card size="small" title="知识库树">
            {dbs.length === 0 && <Empty description="暂无知识库" />}
            {dbs.map((db) => (
              <div key={db.kb_id} onClick={() => setSelectedKb(db.kb_id)} style={{
                padding: '10px 12px', borderRadius: 6, cursor: 'pointer', marginBottom: 6,
                background: selectedKb === db.kb_id ? '#1d2b45' : COLORS.bg,
                border: `1px solid ${selectedKb === db.kb_id ? COLORS.primary : COLORS.border}`,
              }}>
                <div><Text code strong>{db.kb_id}</Text></div>
                <div style={{ fontSize: 11, color: COLORS.muted, marginTop: 4 }}>
                  {db.doc_count} 文档 · {db.chunk_count} 分片
                </div>
              </div>
            ))}
          </Card>
        </Col>
        <Col xs={24} md={18}>
          <Card size="small" title={`文档与分片 · ${selectedKb || ''}`} extra={<Button size="small" icon={<ReloadOutlined />} onClick={load}>刷新</Button>}>
            <Dragger {...uploadProps} style={{ background: COLORS.bg, borderColor: COLORS.border, marginBottom: 14 }}>
              <p className="ant-upload-drag-icon"><InboxOutlined style={{ color: COLORS.primary }} /></p>
              <p className="ant-upload-text">拖拽或点击上传 SOP 文档（.txt / .md / .pdf，≤ 2MB，Admin）</p>
              <p className="ant-upload-hint">上传后自动父子分块 + 向量化 + 重建索引，并触发语义缓存失效</p>
            </Dragger>
            <Table
              rowKey="chunk_id" size="small" pagination={{ pageSize: 8 }}
              dataSource={chunks}
              columns={[
                { title: '文档标题', dataIndex: 'title', render: (v, r) => <Space><Text>{v}</Text><Tag>{r.dept}</Tag><Tag color={r.security_level === 'L1' ? 'blue' : 'gold'}>{r.security_level}</Tag></Space> },
                { title: '分片内容', dataIndex: 'snippet', ellipsis: true, render: (v) => <Text type="secondary">{String(v).slice(0, 80)}…</Text> },
                { title: '来源 URI', dataIndex: 'source_uri', ellipsis: true, render: (v) => <Text code style={{ fontSize: 11 }}>{v}</Text> },
                { title: '有效期', dataIndex: 'doc_id', render: (_, r) => <Text style={{ fontSize: 11 }}>{r.doc_id}</Text> },
              ]}
            />
          </Card>
        </Col>
      </Row>
    </Space>
  )
}

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Alert, Button, Card, Col, Drawer, Empty, Form, Input, Modal, Popconfirm, Row, Select, Space,
  Spin, Table, Tag, Tooltip, Typography, Upload, message,
} from 'antd'
import { InboxOutlined, PlusOutlined, ReloadOutlined, UploadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api } from '../api/client'
import { useAuth } from '../App'
import { COLORS } from '../theme'

const { Dragger } = Upload
const { Text } = Typography

const SECURITY_LEVELS = [
  { value: 'L1', label: 'L1 · 公开' },
  { value: 'L2', label: 'L2 · 内部' },
  { value: 'L3', label: 'L3 · 机密' },
]

const DEPT_OPTIONS = ['ALL', '华南', '华东', '华北', '西南', 'FINANCE'].map((d) => ({ value: d, label: d === 'ALL' ? 'ALL · 全员' : d }))

const fmtTime = (v: string) => (v ? v.replace('T', ' ').slice(0, 19) : '-')

const isActiveDoc = (r: any) => r.status === 'pending' || r.status === 'processing'

const statusTag = (r: any) => {
  if (r.status === 'failed') {
    return (
      <Tooltip title={r.error_message || '解析失败'}>
        <Tag color="error" style={{ cursor: 'help' }}>解析失败</Tag>
      </Tooltip>
    )
  }
  if (r.status === 'embedded') return <Tag color="success">已嵌入</Tag>
  if (r.status === 'processing') return <Tag color="processing">解析中</Tag>
  return <Tag>待处理</Tag>
}

export default function KnowledgePage() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'

  const [dbs, setDbs] = useState<any[]>([])
  const [selectedKb, setSelectedKb] = useState<string | null>(null)
  const [docs, setDocs] = useState<any[]>([])
  const [loadingDocs, setLoadingDocs] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<string | null>(null)

  const [kbOpen, setKbOpen] = useState(false)
  const [kbSubmitting, setKbSubmitting] = useState(false)
  const [kbForm] = Form.useForm()

  const [docOpen, setDocOpen] = useState(false)
  const [docSubmitting, setDocSubmitting] = useState(false)
  const [editingDoc, setEditingDoc] = useState<any | null>(null)
  const [docForm] = Form.useForm()

  const [chunksOpen, setChunksOpen] = useState(false)
  const [chunksLoading, setChunksLoading] = useState(false)
  const [chunksTitle, setChunksTitle] = useState('')
  const [chunks, setChunks] = useState<any[]>([])

  const [pendingFiles, setPendingFiles] = useState<any[]>([])
  const [uploading, setUploading] = useState(false)
  const [uploadProgress, setUploadProgress] = useState<{ done: number; total: number } | null>(null)
  const [uploadResult, setUploadResult] = useState<any | null>(null)

  const prevActiveRef = useRef(false)
  const pollKbRef = useRef<string | null>(null)

  const loadDbs = useCallback(async () => {
    try {
      const r = await api('/api/kb/databases')
      const items: any[] = r.items || []
      setDbs(items)
      setSelectedKb((prev) => (prev && items.some((d) => d.kb_id === prev) ? prev : items[0]?.kb_id ?? null))
    } catch (e: any) { setError(e.message) }
  }, [])

  const loadDocs = useCallback(async (kbId: string | null, silent = false) => {
    if (!kbId) { setDocs([]); return }
    if (!silent) setLoadingDocs(true)
    try {
      const r = await api(`/api/kb/docs?kb_id=${encodeURIComponent(kbId)}`)
      setDocs(r.items || [])
    } catch (e: any) {
      if (!silent) setError(e.message)
    } finally {
      if (!silent) setLoadingDocs(false)
    }
  }, [])

  const refresh = useCallback(async () => {
    await loadDbs()
    await loadDocs(selectedKb)
  }, [loadDbs, loadDocs, selectedKb])

  useEffect(() => { loadDbs() }, [loadDbs])
  useEffect(() => { loadDocs(selectedKb) }, [selectedKb, loadDocs])

  const hasActiveDocs = docs.some((d: any) => isActiveDoc(d))

  // 存在 pending/processing 文档时每 2 秒静默轮询，全部进入终态后停止
  useEffect(() => {
    if (!selectedKb || !hasActiveDocs) return
    const timer = setInterval(() => {
      loadDocs(selectedKb, true)
      loadDbs()
    }, 2000)
    return () => clearInterval(timer)
  }, [hasActiveDocs, selectedKb, loadDocs, loadDbs])

  // 后台解析全部进入终态时提示成功/失败数量
  useEffect(() => {
    if (hasActiveDocs) {
      pollKbRef.current = selectedKb
      prevActiveRef.current = true
      return
    }
    if (prevActiveRef.current && pollKbRef.current === selectedKb && docs.length) {
      const failed = docs.filter((d: any) => d.status === 'failed').length
      if (failed > 0) {
        message.warning(`后台解析完成：成功 ${docs.length - failed} 个，失败 ${failed} 个（悬停失败标签查看原因）`)
      } else {
        message.success('后台解析全部完成')
      }
    }
    prevActiveRef.current = false
  }, [hasActiveDocs, docs, selectedKb])

  // 批量上传受理后：等所有被受理文档出现且进入终态，把受理结果刷新为最终解析结果
  useEffect(() => {
    if (!uploadResult || !uploadResult.pending) return
    const accepted = (uploadResult.items || []).filter((it: any) => it.ok)
    if (hasActiveDocs) return
    const byId: Record<string, any> = {}
    docs.forEach((d: any) => { byId[d.doc_id] = d })
    if (accepted.length > 0 && accepted.some((it: any) => !byId[it.doc_id])) return
    const items = (uploadResult.items || []).map((it: any) => {
      if (!it.ok) return it
      const finalDoc = byId[it.doc_id]
      if (!finalDoc) return { ...it, status: 'failed', error: '文档记录已不存在' }
      return { ...it, status: finalDoc.status, error: finalDoc.error_message || undefined }
    })
    const success = items.filter((it: any) => it.ok && it.status === 'embedded').length
    setUploadResult({ total: items.length, succeeded: success, failed: items.length - success, pending: 0, items })
  }, [uploadResult, hasActiveDocs, docs])

  const createKb = async () => {
    let values: any
    try { values = await kbForm.validateFields() } catch { return }
    setKbSubmitting(true)
    try {
      await api('/api/kb/databases', { method: 'POST', body: JSON.stringify(values) })
      message.success(`知识库 ${values.kb_id} 已创建，可开始上传文档`)
      setKbOpen(false)
      kbForm.resetFields()
      await loadDbs()
      setSelectedKb(values.kb_id)
    } catch (e: any) { message.error(e.message) } finally { setKbSubmitting(false) }
  }

  const openChunks = async (doc: any) => {
    setChunksOpen(true)
    setChunksLoading(true)
    setChunksTitle(doc.title)
    setChunks([])
    try {
      const r = await api(`/api/kb/docs/${doc.doc_id}/chunks`)
      setChunks(r.items || [])
    } catch (e: any) { message.error(e.message) } finally { setChunksLoading(false) }
  }

  const openEdit = async (doc: any) => {
    try {
      const d = await api(`/api/kb/docs/${doc.doc_id}`)
      setEditingDoc(d)
      docForm.setFieldsValue({
        title: d.title, dept: d.dept, security_level: d.security_level,
        effective_from: d.effective_from, effective_to: d.effective_to, content: d.content,
      })
      setDocOpen(true)
    } catch (e: any) { message.error(e.message) }
  }

  const submitEdit = async () => {
    if (!editingDoc) return
    let values: any
    try { values = await docForm.validateFields() } catch { return }
    setDocSubmitting(true)
    try {
      const r = await api(`/api/kb/docs/${editingDoc.doc_id}`, { method: 'PATCH', body: JSON.stringify(values) })
      message.success(r.reembedded ? '已保存，后台重新嵌入中…' : '已保存')
      setDocOpen(false)
      refresh()
    } catch (e: any) { message.error(e.message) } finally { setDocSubmitting(false) }
  }

  const reembed = async (doc: any) => {
    setBusy(doc.doc_id)
    try {
      await api(`/api/kb/docs/${doc.doc_id}/reembed`, { method: 'POST' })
      message.success(`「${doc.title}」已提交后台重新嵌入`)
      await refresh()
    } catch (e: any) {
      message.error(e.message)
    } finally { setBusy(null) }
  }

  const toggleDoc = async (doc: any) => {
    setBusy(doc.doc_id)
    try {
      await api(`/api/kb/docs/${doc.doc_id}`, { method: 'PATCH', body: JSON.stringify({ enabled: !doc.enabled }) })
      message.success(doc.enabled ? '已下架：检索不再命中该文档' : '已重新上架')
      refresh()
    } catch (e: any) { message.error(e.message) } finally { setBusy(null) }
  }

  const removeDoc = async (doc: any) => {
    setBusy(doc.doc_id)
    try {
      const r = await api(`/api/kb/docs/${doc.doc_id}`, { method: 'DELETE' })
      message.success(`已删除文档及其 ${r.chunks} 个分片`)
      refresh()
    } catch (e: any) { message.error(e.message) } finally { setBusy(null) }
  }

  const uploadProps = {
    multiple: true,
    accept: '.txt,.md,.pdf',
    fileList: pendingFiles,
    disabled: uploading,
    beforeUpload: () => false, // 不自动上传：先汇总文件，再并发逐个提交单文件接口
    onChange(info: any) {
      const list = info.fileList || []
      if (list.length > 20) message.warning('单次最多导入 20 个文件，仅保留前 20 个')
      setPendingFiles(list.slice(0, 20))
    },
  }

  const uploadOne = async (item: any): Promise<any> => {
    const file = item.originFileObj as File | undefined
    const name = file?.name || item.name || 'upload.txt'
    if (!file) return { file_name: name, ok: false, error: '文件对象丢失，请重新选择' }
    const fd = new FormData()
    fd.append('file', file, name)
    fd.append('kb_id', selectedKb || 'ops-sop')
    fd.append('dept', 'ALL')
    fd.append('security_level', 'L1')
    try {
      const res = await fetch('/api/kb/upload', {
        method: 'POST',
        headers: { Authorization: `Bearer ${localStorage.getItem('agenthub_token') || ''}` },
        body: fd,
      })
      const body = await res.json().catch(() => ({}))
      if (!res.ok) {
        if (res.status === 413 && typeof body.detail !== 'string') {
          throw new Error('请求体超过网关大小限制（单文件 ≤ 20MB）')
        }
        throw new Error(typeof body.detail === 'string' ? body.detail : `HTTP ${res.status}`)
      }
      return { file_name: name, ok: true, doc_id: body.doc_id, status: body.status || 'pending' }
    } catch (e: any) {
      return { file_name: name, ok: false, error: e.message }
    }
  }

  const startBatchImport = async () => {
    if (!pendingFiles.length) {
      message.warning('请先选择要导入的文件')
      return
    }
    const snapshot = pendingFiles.slice(0, 20)
    setUploading(true)
    setUploadResult(null)
    setUploadProgress({ done: 0, total: snapshot.length })
    const results: any[] = new Array(snapshot.length)
    let cursor = 0
    const runner = async () => {
      while (true) {
        const idx = cursor++
        if (idx >= snapshot.length) return
        results[idx] = await uploadOne(snapshot[idx])
        setUploadProgress((prev) => (prev ? { ...prev, done: prev.done + 1 } : prev))
      }
    }
    try {
      const concurrency = Math.min(3, snapshot.length)
      await Promise.all(Array.from({ length: concurrency }, () => runner()))
      const uploadFailed = results.filter((r: any) => !r.ok).length
      const accepted = results.length - uploadFailed
      setUploadResult({
        total: results.length,
        succeeded: accepted,
        failed: uploadFailed,
        pending: accepted,
        items: results,
      })
      setPendingFiles([])
      if (uploadFailed === 0) message.info(`已提交 ${accepted} 个文档，后台解析与嵌入中…`)
      else message.warning(`已提交 ${accepted} 个，另有 ${uploadFailed} 个文件上传失败`)
      await refresh()
    } catch (e: any) {
      message.error(`批量导入失败：${e.message}`)
    } finally {
      setUploading(false)
      setUploadProgress(null)
    }
  }

  const deptOptions = DEPT_OPTIONS.some((o) => o.value === editingDoc?.dept)
    ? DEPT_OPTIONS
    : [...DEPT_OPTIONS, { value: editingDoc?.dept, label: editingDoc?.dept }]

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div>
        <h2 style={{ margin: 0 }}>知识库管理</h2>
        <Text type="secondary">新建知识库 → 并发上传（单文件 ≤ 20MB，单次 ≤ 20 个，后台异步解析）→ 状态自动轮询 → 父子语义分块 · 向量化 → 文档管理（查看分片 / 编辑重嵌 / 上下架 / 删除）</Text>
      </div>
      {error && <Alert type="error" message={error} showIcon closable onClose={() => setError('')} />}

      <Row gutter={12}>
        <Col xs={24} md={6}>
          <Card
            size="small"
            title="知识库树"
            extra={isAdmin && (
              <Button size="small" type="primary" ghost icon={<PlusOutlined />} onClick={() => setKbOpen(true)}>新建</Button>
            )}
          >
            {dbs.length === 0 && <Empty description="暂无知识库" />}
            {dbs.map((db) => (
              <div key={db.kb_id} onClick={() => setSelectedKb(db.kb_id)} style={{
                padding: '10px 12px', borderRadius: 6, cursor: 'pointer', marginBottom: 6,
                background: selectedKb === db.kb_id ? '#1d2b45' : COLORS.bg,
                border: `1px solid ${selectedKb === db.kb_id ? COLORS.primary : COLORS.border}`,
              }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                  <Text strong ellipsis={{ tooltip: db.name || db.kb_id }}>{db.name || db.kb_id}</Text>
                  {selectedKb === db.kb_id && <Tag color="blue" style={{ marginInlineEnd: 0 }}>当前</Tag>}
                </div>
                <div style={{ marginTop: 4 }}><Text code style={{ fontSize: 11 }}>{db.kb_id}</Text></div>
                {db.description && (
                  <div style={{ fontSize: 11, color: COLORS.muted, marginTop: 4 }}>{db.description}</div>
                )}
                <div style={{ fontSize: 11, color: COLORS.muted, marginTop: 4 }}>
                  {db.doc_count} 文档 · {db.chunk_count} 分片
                </div>
              </div>
            ))}
          </Card>
        </Col>

        <Col xs={24} md={18}>
          <Card
            size="small"
            title={`文档管理 · ${selectedKb || ''}`}
            extra={<Button size="small" icon={<ReloadOutlined />} onClick={refresh}>刷新</Button>}
          >
            {isAdmin ? (
              <>
                <Dragger {...uploadProps} style={{ background: COLORS.bg, borderColor: COLORS.border, marginBottom: 10 }}>
                  <p className="ant-upload-drag-icon"><InboxOutlined style={{ color: COLORS.primary }} /></p>
                  <p className="ant-upload-text">拖拽或点击选择文档到「{selectedKb || 'ops-sop'}」，可一次选多个（.txt / .md / .pdf，单文件 ≤ 20MB，Admin）</p>
                  <p className="ant-upload-hint">批量导入按单文件 3 路并发提交（单次 ≤ 20 个）；提交后后台异步解析与嵌入，文档状态自动轮询更新，失败原因悬停可见</p>
                </Dragger>
                <Space style={{ marginBottom: 10 }} wrap>
                  <Button
                    type="primary" icon={<UploadOutlined />} loading={uploading}
                    disabled={!pendingFiles.length} onClick={startBatchImport}
                  >
                    {uploading
                      ? `上传中${uploadProgress ? `…${uploadProgress.done}/${uploadProgress.total}` : ''}`
                      : `开始导入${pendingFiles.length ? `（${pendingFiles.length} 个）` : ''}`}
                  </Button>
                  <Button disabled={uploading || !pendingFiles.length} onClick={() => setPendingFiles([])}>清空选择</Button>
                </Space>
                {uploadResult && (
                  <Alert
                    type={uploadResult.failed ? 'warning' : 'success'} showIcon closable style={{ marginBottom: 10 }}
                    onClose={() => setUploadResult(null)}
                    message={uploadResult.pending > 0
                      ? `批量导入已提交：共 ${uploadResult.total} 个 · 已受理 ${uploadResult.pending} · 上传失败 ${uploadResult.failed}（后台解析中，自动刷新状态）`
                      : `最近一次批量导入：共 ${uploadResult.total} 个 · 成功 ${uploadResult.succeeded} · 失败 ${uploadResult.failed}`}
                    description={uploadResult.failed ? (
                      <ul style={{ margin: 0, paddingLeft: 18 }}>
                        {(uploadResult.items || []).filter((it: any) => !it.ok || it.status === 'failed').map((it: any, idx: number) => (
                          <li key={`${it.file_name}-${idx}`}>
                            <Text>{it.file_name}</Text>：{it.ok ? (it.error || '解析失败') : it.error}
                          </li>
                        ))}
                      </ul>
                    ) : undefined}
                  />
                )}
              </>
            ) : (
              <Alert type="info" showIcon style={{ marginBottom: 14 }} message="只读模式：批量导入、编辑、重新嵌入与删除仅 Admin 可操作" />
            )}

            <Table
              rowKey="doc_id" size="small" loading={loadingDocs} pagination={{ pageSize: 8 }}
              dataSource={docs} scroll={{ x: 1180 }}
              columns={[
                {
                  title: '文档标题', dataIndex: 'title', width: 240,
                  render: (v, r) => (
                    <Space size={4} wrap>
                      <Text strong>{v}</Text>
                      <Tag>{r.dept}</Tag>
                      <Tag color={r.security_level === 'L1' ? 'blue' : 'gold'}>{r.security_level}</Tag>
                    </Space>
                  ),
                },
                {
                  title: '状态', key: 'status', width: 130,
                  render: (_, r) => (
                    <Space size={4} wrap>
                      {statusTag(r)}
                      {!r.enabled && <Tag>已下架</Tag>}
                    </Space>
                  ),
                },
                { title: '分片数', dataIndex: 'chunk_count', width: 76, align: 'right' },
                {
                  title: '来源 URI', dataIndex: 'source_uri', width: 160, ellipsis: true,
                  render: (v) => <Text code style={{ fontSize: 11 }}>{v}</Text>,
                },
                {
                  title: '有效期', key: 'validity', width: 190,
                  render: (_, r) => (
                    <Space size={4} wrap>
                      <Text style={{ fontSize: 11 }}>{r.effective_from} ~ {r.effective_to}</Text>
                      {r.effective_to && r.effective_to < dayjs().format('YYYY-MM-DD') && <Tag color="warning">已过期</Tag>}
                    </Space>
                  ),
                },
                {
                  title: '更新时间', dataIndex: 'updated_at', width: 150,
                  render: (v) => <Text style={{ fontSize: 11 }}>{fmtTime(v)}</Text>,
                },
                {
                  title: '操作', key: 'actions', width: 300, fixed: 'right',
                  render: (_, r) => (
                    <Space size={0} wrap>
                      <Button type="link" size="small" onClick={() => openChunks(r)}>查看分片</Button>
                      {isAdmin && (
                        <Button type="link" size="small" disabled={isActiveDoc(r) || busy === r.doc_id} onClick={() => openEdit(r)}>
                          编辑
                        </Button>
                      )}
                      {isAdmin && (
                        <Button
                          type="link" size="small" loading={busy === r.doc_id}
                          disabled={isActiveDoc(r)} onClick={() => reembed(r)}
                        >
                          重新嵌入
                        </Button>
                      )}
                      {isAdmin && (
                        <Button type="link" size="small" disabled={busy === r.doc_id} onClick={() => toggleDoc(r)}>
                          {r.enabled ? '下架' : '上架'}
                        </Button>
                      )}
                      {isAdmin && (
                        <Popconfirm
                          title="删除该文档？"
                          description="将同时删除全部分片与向量索引，不可恢复"
                          okText="删除" cancelText="取消" okButtonProps={{ danger: true }}
                          onConfirm={() => removeDoc(r)}
                        >
                          <Button type="link" size="small" danger disabled={busy === r.doc_id}>删除</Button>
                        </Popconfirm>
                      )}
                    </Space>
                  ),
                },
              ]}
            />
          </Card>
        </Col>
      </Row>

      <Modal
        title="新建知识库" open={kbOpen} onOk={createKb} onCancel={() => setKbOpen(false)}
        okText="创建" confirmLoading={kbSubmitting} destroyOnClose={false}
      >
        <Form form={kbForm} layout="vertical" style={{ marginTop: 12 }}>
          <Form.Item
            name="kb_id" label="知识库 ID"
            rules={[
              { required: true, message: '请输入知识库 ID' },
              { pattern: /^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$/, message: '2-64 位字母/数字/下划线/短横线，字母或数字开头' },
            ]}
          >
            <Input placeholder="例如 ops-field" />
          </Form.Item>
          <Form.Item name="name" label="名称" rules={[{ required: true, message: '请输入知识库名称' }]}>
            <Input placeholder="例如 一线实战手册" maxLength={128} />
          </Form.Item>
          <Form.Item name="description" label="说明">
            <Input placeholder="可选，知识库用途说明" maxLength={512} />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={`编辑文档 · ${editingDoc?.doc_id || ''}`} open={docOpen} onOk={submitEdit}
        onCancel={() => setDocOpen(false)} okText="保存" confirmLoading={docSubmitting} width={680}
      >
        <Form form={docForm} layout="vertical" style={{ marginTop: 12 }}>
          <Form.Item name="title" label="标题" rules={[{ required: true, message: '请输入标题' }]}>
            <Input maxLength={255} />
          </Form.Item>
          <Space size={12} wrap>
            <Form.Item name="dept" label="部门" rules={[{ required: true, message: '请选择部门' }]}>
              <Select options={deptOptions} style={{ width: 150 }} />
            </Form.Item>
            <Form.Item name="security_level" label="密级" rules={[{ required: true, message: '请选择密级' }]}>
              <Select options={SECURITY_LEVELS} style={{ width: 150 }} />
            </Form.Item>
            <Form.Item
              name="effective_from" label="生效日期"
              rules={[{ required: true, message: 'YYYY-MM-DD' }, { pattern: /^\d{4}-\d{2}-\d{2}$/, message: '格式 YYYY-MM-DD' }]}
            >
              <Input placeholder="2026-01-01" style={{ width: 150 }} />
            </Form.Item>
            <Form.Item
              name="effective_to" label="失效日期"
              rules={[{ required: true, message: 'YYYY-MM-DD' }, { pattern: /^\d{4}-\d{2}-\d{2}$/, message: '格式 YYYY-MM-DD' }]}
            >
              <Input placeholder="2099-12-31" style={{ width: 150 }} />
            </Form.Item>
          </Space>
          <Form.Item name="content" label="正文（改动后保存将进入后台重新分块与嵌入）" rules={[{ required: true, message: '正文不能为空' }]}>
            <Input.TextArea autoSize={{ minRows: 8, maxRows: 16 }} />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer title={`分片预览 · ${chunksTitle}`} open={chunksOpen} onClose={() => setChunksOpen(false)} width={640}>
        {chunksLoading ? (
          <div style={{ textAlign: 'center', padding: 48 }}><Spin /></div>
        ) : chunks.length === 0 ? (
          <Empty description="暂无分片" />
        ) : (
          <Space direction="vertical" size="small" style={{ width: '100%' }}>
            {chunks.map((c: any) => (
              <Card
                key={c.chunk_id} size="small" style={{ background: COLORS.bg }}
                title={
                  <Space size={6} wrap>
                    <Text code>#{c.chunk_idx}</Text>
                    <Tag>父块 #{c.parent_idx}</Tag>
                    <Tag color="blue">{c.profile_id}</Tag>
                  </Space>
                }
              >
                <Text style={{ whiteSpace: 'pre-wrap', fontSize: 12 }}>{c.content}</Text>
              </Card>
            ))}
          </Space>
        )}
      </Drawer>
    </Space>
  )
}

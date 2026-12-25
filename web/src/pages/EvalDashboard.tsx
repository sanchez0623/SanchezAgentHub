import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Alert, Button, Card, Col, Empty, Progress, Row, Select, Space, Table, Tabs, Tag, Typography, message,
} from 'antd'
import { DownloadOutlined, PlayCircleOutlined, ReloadOutlined } from '@ant-design/icons'
import { api } from '../api/client'
import { COLORS } from '../theme'
import { useAuth } from '../App'

const { Text } = Typography

const DIMS: Record<string, string> = {
  accuracy: '准确', completeness: '完整', relevance: '相关',
  low_hallucination: '低幻觉', tool_usage: '工具', efficiency: '效率',
}

export default function EvalDashboard() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const [reports, setReports] = useState<any[]>([])
  const [cases, setCases] = useState<any[]>([])
  const [current, setCurrent] = useState<any>(null)
  const [progress, setProgress] = useState<any>(null)
  const [ab, setAb] = useState<any[]>([])
  const [abStatus, setAbStatus] = useState<any>(null)
  const [abRunning, setAbRunning] = useState(false)
  const [tabKey, setTabKey] = useState('reports')
  const notifiedTaskRef = useRef<string | null>(null)
  const [mode, setMode] = useState<string | undefined>(undefined)
  const [rag, setRag] = useState(true)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    if (!isAdmin) return
    try {
      const [r, c] = await Promise.all([api('/api/eval/reports'), api('/api/eval/cases')])
      setReports(r.items || [])
      setCases(c.items || [])
      if (r.items?.length) setCurrent(r.items[0])
    } catch (e: any) { setError(e.message) }
  }, [isAdmin])

  useEffect(() => {
    load()
    if (!isAdmin) return
    // 进入页面时恢复正在运行的 A/B 进度，或回显最近一次已持久化的 A/B 结果
    api('/api/eval/ab/status').then((s) => {
      setAbStatus(s)
      if (Array.isArray(s.combinations) && s.combinations.length) setAb(s.combinations)
      setAbRunning(s.status === 'running')
    }).catch(() => { /* ignore */ })
  }, [load, isAdmin])

  useEffect(() => {
    if (!abRunning) return
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const tick = async () => {
      try {
        const s = await api('/api/eval/ab/status')
        if (cancelled) return
        setAbStatus(s)
        if (Array.isArray(s.combinations)) setAb(s.combinations)
        if (s.status === 'running') {
          timer = setTimeout(tick, 2000)
          return
        }
        setAbRunning(false)
        if (s.status === 'done' && notifiedTaskRef.current !== s.taskId) {
          notifiedTaskRef.current = s.taskId
          message.success(`四模式 A/B + RAG 开关对比完成（${s.combinations?.length || 0} 组）`)
          load()
        } else if (s.status === 'error') {
          setError(`A/B 对比任务中断：${s.error || '未知错误'}（已完成的组合结果已保留）`)
          load()
        }
      } catch {
        if (!cancelled) timer = setTimeout(tick, 5000)
      }
    }
    tick()
    return () => { cancelled = true; if (timer) clearTimeout(timer) }
  }, [abRunning, load])

  const run = async (abMode = false) => {
    if (!isAdmin) return
    setError('')
    if (abMode) {
      setAbRunning(true)
      setAbStatus(null)
      setAb([])
      setTabKey('ab')
      try {
        await api('/api/eval/ab', {
          method: 'POST', body: JSON.stringify({ modes: ['workflow', 'plan_execute', 'react', 'supervisor'], enable_rag_options: [true, false] }),
        })
      } catch (e: any) {
        // 若后端已有任务在跑（409），直接接入现有任务的轮询
        if (String(e.message).includes('正在运行')) {
          message.info(e.message)
        } else {
          setAbRunning(false)
          setError(e.message)
        }
      }
      return
    }
    setRunning(true)
    try {
      const r = await api('/api/eval/run', {
        method: 'POST', body: JSON.stringify({ run_name: `console-${new Date().toISOString().slice(11, 19)}`, mode, enable_rag: rag }),
      })
      setProgress(r.summary)
      setCurrent({ report_id: r.reportId, summary: r.summary, created_at: new Date().toISOString() })
      message.success(`评测完成：综合分 ${r.summary.overall_score} · 门禁${r.summary.gate_passed ? '通过' : '未通过'}`)
      load()
    } catch (e: any) { setError(e.message) } finally { setRunning(false) }
  }

  const exportReport = async (reportId: string, fmt: 'markdown' | 'json') => {
    try {
      const res = await fetch(`/api/eval/export?report_id=${reportId}&fmt=${fmt}`, {
        headers: { Authorization: `Bearer ${localStorage.getItem('agenthub_token') || ''}` },
      })
      const blob = await res.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `agenthub-eval-${reportId.slice(0, 8)}.${fmt === 'json' ? 'json' : 'md'}`
      a.click()
      URL.revokeObjectURL(url)
    } catch (e: any) { message.error(e.message) }
  }

  if (!isAdmin) {
    return <Alert type="info" showIcon message="评测中心运行与报告导出限 Admin（后端 /api/eval/run 强制校验 eval:run scope）" />
  }

  const summary = current?.summary || progress
  const details = current?.summary ? undefined : undefined

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div>
        <h2 style={{ margin: 0 }}>评测中心 · 6 维 Judge 与 CI 门禁</h2>
        <Text type="secondary">预置 29 条用例 / 分组管理 / 4 模式 A/B / RAG 开关对比 / 历史趋势 / Markdown·JSON 导出</Text>
      </div>
      {error && <Alert type="error" message={error} showIcon />}
      <Card size="small" title="运行控制条">
        <Space wrap>
          <Text type="secondary">模式：</Text>
          <Select allowClear placeholder="Auto（选择器）" value={mode} onChange={setMode} style={{ width: 170 }}
            options={[
              { value: 'workflow', label: 'Workflow' },
              { value: 'plan_execute', label: 'Plan-and-Execute' },
              { value: 'react', label: 'ReAct' },
              { value: 'supervisor', label: 'Supervisor' },
            ]} />
          <Text type="secondary">RAG：</Text>
          <Select value={rag} onChange={setRag} style={{ width: 100 }}
            options={[{ value: true, label: '开启' }, { value: false, label: '关闭' }]} />
          <Button type="primary" icon={<PlayCircleOutlined />} loading={running} onClick={() => run(false)}>运行 29 条评测</Button>
          <Button icon={<PlayCircleOutlined />} loading={abRunning} onClick={() => run(true)}>四模式 A/B 对比</Button>
          <Button icon={<ReloadOutlined />} onClick={load}>刷新</Button>
        </Space>
      </Card>

      {summary && (
        <Row gutter={12}>
          <Col xs={24} md={8}>
            <Card size="small" title="综合分与门禁">
              <div style={{ textAlign: 'center', padding: '12px 0' }}>
                <div style={{ fontSize: 42, fontWeight: 700, color: summary.gate_passed ? COLORS.success : COLORS.danger }}>
                  {summary.overall_score}
                </div>
                <Tag color={summary.gate_passed ? 'success' : 'error'}>
                  基线 {summary.baseline_score} · {summary.gate_passed ? '门禁通过' : '门禁阻断'}
                </Tag>
                <div style={{ marginTop: 10, fontSize: 12, color: COLORS.muted }}>
                  P95 {summary.p95_latency_ms}ms · 工具参数准确率 {summary.tool_arg_accuracy} · 用例 {summary.case_count}
                </div>
              </div>
            </Card>
          </Col>
          <Col xs={24} md={16}>
            <Card size="small" title="6 维评测均分">
              <Row gutter={[12, 10]}>
                {Object.entries(summary.dimension_means || {}).map(([k, v]: any) => (
                  <Col xs={12} md={8} key={k}>
                    <div style={{ fontSize: 12 }}>{DIMS[k] || k}</div>
                    <Progress percent={Number(v) * 100} size="small" showInfo={true}
                      format={() => Number(v).toFixed(2)} strokeColor={COLORS.primary} />
                  </Col>
                ))}
              </Row>
            </Card>
          </Col>
        </Row>
      )}

      {abRunning && (
        <Alert
          type="info"
          showIcon
          message={
            `四模式 A/B 对比后台运行中（组合 ${abStatus?.done ?? 0}/${abStatus?.total || 8}）`
            + (abStatus?.progress?.current_mode
              ? ` · 当前 ${abStatus.progress.current_mode} / RAG ${abStatus.progress.current_rag ? '开' : '关'} · 用例 ${abStatus.progress.case_done ?? 0}/${abStatus.progress.case_total || '-'}`
              : '')
          }
          description={
            <Progress
              percent={abStatus?.total ? Math.round((Number(abStatus?.done || 0) / Number(abStatus.total)) * 100) : 0}
              size="small"
              strokeColor={COLORS.primary}
            />
          }
        />
      )}

      <Card size="small" title="评测报告历史与导出">
        <Tabs
          activeKey={tabKey}
          onChange={setTabKey}
          items={[
            {
              key: 'reports', label: `历史报告 (${reports.length})`,
              children: <Table rowKey="report_id" size="small" pagination={{ pageSize: 8 }}
                dataSource={reports}
                onRow={(r) => ({ onClick: () => setCurrent(r) })}
                columns={[
                  { title: '运行名', dataIndex: 'run_name' },
                  { title: '综合分', dataIndex: ['summary', 'overall_score'], align: 'right', render: (v) => <Tag color={v >= 0.85 ? 'success' : 'warning'}>{v}</Tag> },
                  { title: '门禁', dataIndex: ['summary', 'gate_passed'], render: (v) => <Tag color={v ? 'success' : 'error'}>{v ? '通过' : '未通过'}</Tag> },
                  { title: 'P95(ms)', dataIndex: ['summary', 'p95_latency_ms'], align: 'right' },
                  { title: '时间', dataIndex: 'created_at', render: (v) => String(v).slice(5, 19) },
                  {
                    title: '导出', key: 'export', render: (_, r) => (
                      <Space>
                        <Button size="small" icon={<DownloadOutlined />} onClick={(e) => { e.stopPropagation(); exportReport(r.report_id, 'markdown') }}>MD</Button>
                        <Button size="small" icon={<DownloadOutlined />} onClick={(e) => { e.stopPropagation(); exportReport(r.report_id, 'json') }}>JSON</Button>
                      </Space>
                    ),
                  },
                ]}
              />,
            },
            {
              key: 'cases', label: `用例集 (${cases.length})`,
              children: <Table rowKey="case_id" size="small" pagination={{ pageSize: 10 }} dataSource={cases}
                columns={[
                  { title: '名称', dataIndex: 'name' },
                  { title: '分组', dataIndex: 'group_name', render: (v) => <Tag color="blue">{v}</Tag> },
                  { title: '输入', dataIndex: 'query', ellipsis: true },
                  { title: '期望模式', dataIndex: 'expected_mode' },
                  { title: '应拒答', dataIndex: 'should_refuse', render: (v) => v ? <Tag color="warning">是</Tag> : '-' },
                ]}
              />,
            },
            {
              key: 'ab', label: `A/B 对比 (${ab.length})`,
              children: ab.length ? (
                <Table rowKey={(r) => `${r.mode}-${r.enable_rag}`} size="small" pagination={false} dataSource={ab}
                  columns={[
                    { title: '模式', dataIndex: 'mode', render: (v) => <Tag color="blue">{v}</Tag> },
                    { title: 'RAG', dataIndex: 'enable_rag', render: (v) => v ? '开' : '关' },
                    { title: '综合分', dataIndex: 'overall_score', align: 'right' },
                    { title: 'P95(ms)', dataIndex: 'p95_latency_ms', align: 'right' },
                    { title: '工具参数准确率', dataIndex: 'tool_arg_accuracy', align: 'right' },
                  ]}
                />
              ) : <Empty description={abRunning ? '后台任务运行中，每组完成后将实时展示' : '点击上方「四模式 A/B 对比」生成数据'} />,
            },
          ]}
        />
      </Card>
    </Space>
  )
}

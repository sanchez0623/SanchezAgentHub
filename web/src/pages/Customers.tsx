import { useEffect, useState } from 'react'
import { Alert, Card, Descriptions, Drawer, Empty, Input, Space, Table, Tag, Typography } from 'antd'
import { api } from '../api/client'
import { COLORS } from '../theme'

const { Text } = Typography

export default function CustomersPage() {
  const [rows, setRows] = useState<any[]>([])
  const [regions, setRegions] = useState('')
  const [selected, setSelected] = useState<any>(null)
  const [error, setError] = useState('')

  const load = async (reg = regions) => {
    try {
      const r = await api(`/api/customers?regions=${encodeURIComponent(reg)}&row_limit=200`)
      setRows(r.rows || [])
    } catch (e: any) { setError(e.message) }
  }

  useEffect(() => { load() }, [])

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div>
        <h2 style={{ margin: 0 }}>客户只读视图</h2>
        <Text type="secondary">Data Gateway 白名单模板 + 行列级权限：regions 由 JWT dept 取交集注入，模型不可自由指定</Text>
      </div>
      {error && <Alert type="error" message={error} showIcon />}
      <Card size="small">
        <Space style={{ marginBottom: 12 }}>
          <Text type="secondary">区域筛选：</Text>
          <Input
            placeholder="如 华南（越权区域将被自动收窄）" value={regions}
            onChange={(e) => setRegions(e.target.value)} onPressEnter={() => load()} style={{ width: 260 }}
            size="small"
          />
          <ButtonSmall onClick={() => load()}>查询</ButtonSmall>
          <ButtonSmall onClick={() => { setRegions(''); load('') }}>重置</ButtonSmall>
        </Space>
        {rows.length === 0 ? <Empty description="当前权限范围内无客户数据" /> : (
          <Table rowKey="customer_id" size="small" dataSource={rows}
            onRow={(r) => ({ onClick: () => setSelected(r) })}
            columns={[
              { title: '客户 ID', dataIndex: 'customer_id', render: (v) => <Text code>{v}</Text> },
              { title: '客户名称', dataIndex: 'name' },
              { title: '区域', dataIndex: 'region', render: (v) => <Tag color="blue">{v}</Tag> },
              { title: '等级', dataIndex: 'tier', render: (v) => <Tag color={v === 'KA' ? 'gold' : 'default'}>{v}</Tag> },
              { title: '归属人', dataIndex: 'owner' },
              { title: '联系方式', dataIndex: 'contact' },
            ]}
          />
        )}
      </Card>
      <Drawer open={Boolean(selected)} onClose={() => setSelected(null)} title="客户详情 · CrmPanel" width={420}>
        {selected && (
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label="客户名称">{selected.name}</Descriptions.Item>
            <Descriptions.Item label="客户 ID">{selected.customer_id}</Descriptions.Item>
            <Descriptions.Item label="区域">{selected.region}</Descriptions.Item>
            <Descriptions.Item label="等级">{selected.tier}</Descriptions.Item>
            <Descriptions.Item label="归属人">{selected.owner}</Descriptions.Item>
            <Descriptions.Item label="联系方式">{selected.contact}</Descriptions.Item>
          </Descriptions>
        )}
      </Drawer>
    </Space>
  )
}

function ButtonSmall({ children, onClick }: { children: React.ReactNode; onClick: () => void }) {
  return <button onClick={onClick} style={{
    padding: '4px 12px', background: COLORS.primary, color: '#fff', border: 'none',
    borderRadius: 6, cursor: 'pointer', fontSize: 12,
  }}>{children}</button>
}

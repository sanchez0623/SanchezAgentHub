import { theme as antdTheme, type ThemeConfig } from 'antd'

export const COLORS = {
  bg: '#0f1115',
  panel: '#171a21',
  border: '#262b36',
  primary: '#3b82f6',
  tool: '#a855f7',
  success: '#22c55e',
  approval: '#f59e0b',
  danger: '#ef4444',
  citation: '#06b6d4',
  text: '#e5e7eb',
  muted: '#8b95a5',
}

export const theme: ThemeConfig = {
  algorithm: antdTheme.darkAlgorithm,
  token: {
    colorBgBase: COLORS.bg,
    colorBgContainer: COLORS.panel,
    colorBgElevated: '#1d212b',
    colorBgLayout: COLORS.bg,
    colorBorder: COLORS.border,
    colorBorderSecondary: COLORS.border,
    colorPrimary: COLORS.primary,
    colorText: COLORS.text,
    colorTextSecondary: COLORS.muted,
    colorTextTertiary: '#647084',
    colorSuccess: COLORS.success,
    colorWarning: COLORS.approval,
    colorError: COLORS.danger,
    colorInfo: COLORS.citation,
    borderRadius: 8,
    fontFamily: "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif",
    fontFamilyCode: "'JetBrains Mono', 'SFMono-Regular', Consolas, monospace",
  },
  components: {
    Layout: {
      siderBg: COLORS.panel,
      headerBg: '#12151b',
      bodyBg: COLORS.bg,
      headerHeight: 56,
    },
    Menu: {
      darkItemBg: COLORS.panel,
      darkSubMenuItemBg: COLORS.panel,
      darkItemSelectedBg: '#1d2b45',
    },
    Card: { colorBgContainer: COLORS.panel },
    Table: { colorBgContainer: COLORS.panel, headerBg: '#1c202a' },
  },
}
